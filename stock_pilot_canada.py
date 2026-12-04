"""
STOCK PILOT — Canadian stock signal dashboard
Educational research tool. It does NOT place trades.
Market data: Yahoo Finance via yfinance; data may be delayed or unavailable.
"""

import math
from datetime import datetime, timezone

import pandas as pd
import streamlit as st
import yfinance as yf

st.set_page_config(page_title="STOCK PILOT", page_icon="📈", layout="wide")

UNIVERSE = {
    "Energy": ["CNQ.TO", "SU.TO", "CVE.TO", "IMO.TO", "WCP.TO"],
    "Banking": ["RY.TO", "TD.TO", "BNS.TO", "BMO.TO", "CM.TO"],
    "Mining": ["AEM.TO", "ABX.TO", "FNV.TO", "WPM.TO", "TECK-B.TO"],
    "Technology": ["SHOP.TO", "CSU.TO", "GIB-A.TO", "OTEX.TO", "KXS.TO"],
}

NAMES = {
    "CNQ.TO": "Canadian Natural Resources",
    "SU.TO": "Suncor Energy",
    "CVE.TO": "Cenovus Energy",
    "IMO.TO": "Imperial Oil",
    "WCP.TO": "Whitecap Resources",
    "RY.TO": "Royal Bank of Canada",
    "TD.TO": "Toronto-Dominion Bank",
    "BNS.TO": "Bank of Nova Scotia",
    "BMO.TO": "Bank of Montreal",
    "CM.TO": "CIBC",
    "AEM.TO": "Agnico Eagle Mines",
    "ABX.TO": "Barrick Mining",
    "FNV.TO": "Franco-Nevada",
    "WPM.TO": "Wheaton Precious Metals",
    "TECK-B.TO": "Teck Resources",
    "SHOP.TO": "Shopify",
    "CSU.TO": "Constellation Software",
    "GIB-A.TO": "CGI",
    "OTEX.TO": "OpenText",
    "KXS.TO": "Kinaxis",
}

SECTOR_EMOJI = {"Energy": "🛢️", "Banking": "🏦", "Mining": "⛏️", "Technology": "💻"}


def rsi(series, period=14):
    delta = series.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False).mean()
    rs = gain / loss.replace(0, float("nan"))
    return 100 - (100 / (1 + rs))


@st.cache_data(ttl=900, show_spinner=False)
def fetch_history(tickers):
    raw = yf.download(
        tickers=list(tickers),
        period="9mo",
        interval="1d",
        auto_adjust=True,
        group_by="ticker",
        progress=False,
        threads=True,
    )
    result = {}
    if raw is None or raw.empty:
        return result
    for ticker in tickers:
        try:
            if isinstance(raw.columns, pd.MultiIndex):
                frame = raw[ticker].copy()
            else:
                frame = raw.copy()
            frame = frame.dropna(subset=["Close"])
            if len(frame) >= 55:
                result[ticker] = frame
        except Exception:
            continue
    return result


def analyze(ticker, frame, capital, max_position_pct, risk_pct):
    close = frame["Close"].dropna()
    volume = frame["Volume"].fillna(0)
    if len(close) < 55:
        return None

    sma20 = close.rolling(20).mean()
    sma50 = close.rolling(50).mean()
    r = rsi(close)
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    macd = ema12 - ema26
    signal_line = macd.ewm(span=9, adjust=False).mean()
    atr = pd.concat(
        [
            frame["High"] - frame["Low"],
            (frame["High"] - close.shift()).abs(),
            (frame["Low"] - close.shift()).abs(),
        ],
        axis=1,
    ).max(axis=1).rolling(14).mean()

    price = float(close.iloc[-1])
    s20 = float(sma20.iloc[-1])
    s50 = float(sma50.iloc[-1])
    rsi_now = float(r.iloc[-1])
    macd_now = float(macd.iloc[-1])
    macd_signal = float(signal_line.iloc[-1])
    atr_now = float(atr.iloc[-1]) if pd.notna(atr.iloc[-1]) else price * 0.03
    avg_vol = float(volume.rolling(20).mean().iloc[-1])
    vol_now = float(volume.iloc[-1])
    vol_ratio = vol_now / avg_vol if avg_vol > 0 else 0

    score = 0
    reasons = []
    if price > s20:
        score += 1
        reasons.append("Price above 20-day average")
    if s20 > s50:
        score += 1
        reasons.append("20-day trend above 50-day trend")
    if macd_now > macd_signal:
        score += 1
        reasons.append("MACD bullish")
    if 45 <= rsi_now <= 68:
        score += 1
        reasons.append("RSI in constructive range")
    if vol_ratio >= 1.0:
        score += 1
        reasons.append("Volume at/above 20-day average")

    if price < s20 and macd_now < macd_signal:
        action = "SELL / REVIEW"
    elif score >= 4 and price > s50 and rsi_now < 70:
        action = "BUY WATCH"
    elif score <= 1:
        action = "AVOID / REVIEW"
    else:
        action = "HOLD / WATCH"

    stop = max(0.01, price - (2 * atr_now))
    target = price + (3 * atr_now)
    risk_budget = capital * (risk_pct / 100)
    max_dollars = capital * (max_position_pct / 100)
    risk_per_share = max(price - stop, 0.01)
    shares_by_risk = math.floor(risk_budget / risk_per_share)
    shares_by_cap = math.floor(max_dollars / price)
    suggested_shares = max(0, min(shares_by_risk, shares_by_cap))
    suggested_value = suggested_shares * price

    return {
        "Ticker": ticker,
        "Company": NAMES.get(ticker, ticker),
        "Price (CAD)": price,
        "Signal": action,
        "Score / 5": score,
        "RSI (14)": rsi_now,
        "Volume vs avg": vol_ratio,
        "Stop reference": stop,
        "Target reference": target,
        "Shares (whole)": suggested_shares,
        "Position value (CAD)": suggested_value,
        "Reasons": "; ".join(reasons) if reasons else "Few bullish conditions",
    }


st.title("📈 STOCK PILOT")
st.caption("Canadian stock signal dashboard • TSX-listed watchlist • CAD • Research only — no orders are placed")

with st.sidebar:
    st.header("Trading settings")
    capital = st.number_input("Starting capital (CAD)", min_value=100.0, value=500.0, step=50.0)
    risk_profile = st.selectbox("Risk profile", ["Low", "Medium", "High"], index=1)
    max_position_pct = st.slider("Maximum position per stock", 5, 40, 20, 5)
    risk_pct = {"Low": 0.5, "Medium": 1.0, "High": 1.5}[risk_profile]
    st.caption(f"Risk budget: {risk_pct:.1f}% of account per trade idea. Position cap is separate.")
    selected_sectors = st.multiselect(
        "Sectors to scan",
        list(UNIVERSE.keys()),
        default=["Energy", "Banking", "Mining", "Technology"],
    )
    st.divider()
    st.caption("Data provider: Yahoo Finance through yfinance. Quotes are not guaranteed real-time.")
    refresh = st.button("Refresh market data", use_container_width=True)

if refresh:
    st.cache_data.clear()

tickers = [ticker for sector in selected_sectors for ticker in UNIVERSE[sector]]
if not tickers:
    st.info("Choose at least one sector in the sidebar.")
    st.stop()

col1, col2, col3, col4 = st.columns(4)
col1.metric("Starting capital", f"${capital:,.2f} CAD")
col2.metric("Max position", f"${capital * max_position_pct / 100:,.2f} CAD")
col3.metric("Risk budget / idea", f"${capital * risk_pct / 100:,.2f} CAD")
col4.metric("Stocks in scan", len(tickers))

st.info(
    "Signals are screening prompts, not personalized instructions or guaranteed predictions. "
    "Check the quote, spread, company news and order details in Wealthsimple before deciding."
)

with st.spinner("Downloading recent daily price history..."):
    history = fetch_history(tuple(tickers))

rows = []
for ticker, frame in history.items():
    sector = next((s for s, names in UNIVERSE.items() if ticker in names), "Other")
    item = analyze(ticker, frame, capital, max_position_pct, risk_pct)
    if item:
        item["Sector"] = sector
        rows.append(item)

if not rows:
    st.error("No usable price history was returned. Try refreshing later or check your internet connection.")
    st.stop()

data = pd.DataFrame(rows)
data["Signal order"] = data["Signal"].map(
    {"BUY WATCH": 0, "HOLD / WATCH": 1, "SELL / REVIEW": 2, "AVOID / REVIEW": 3}
)
data = data.sort_values(["Signal order", "Score / 5"], ascending=[True, False])

st.subheader("Market scan")
display = data[
    ["Ticker", "Company", "Sector", "Price (CAD)", "Signal", "Score / 5", "RSI (14)", "Volume vs avg"]
].copy()
st.dataframe(
    display.style.format(
        {
            "Price (CAD)": "${:.2f}",
            "RSI (14)": "{:.1f}",
            "Volume vs avg": "{:.2f}x",
        }
    ),
    use_container_width=True,
    hide_index=True,
)

st.subheader("Trade planning details")
choice = st.selectbox(
    "Select a stock to inspect",
    data["Ticker"].tolist(),
    format_func=lambda t: f"{t} — {NAMES.get(t, t)}",
)
selected = data[data["Ticker"] == choice].iloc[0]
a, b, c = st.columns(3)
a.metric("Latest daily close", f"${selected['Price (CAD)']:.2f} CAD")
b.metric("Signal", selected["Signal"])
c.metric("Technical score", f"{int(selected['Score / 5'])}/5")

d, e, f = st.columns(3)
d.metric("Stop reference", f"${selected['Stop reference']:.2f}")
e.metric("Target reference", f"${selected['Target reference']:.2f}")
f.metric("Whole-share estimate", f"{int(selected['Shares (whole)'])} shares")

st.write("**Why it scored this way**")
st.write(selected["Reasons"])
st.caption(
    f"Estimated position value: ${selected['Position value (CAD)']:.2f}. "
    "Share estimate uses whole shares and the selected account-risk budget; actual fills, fees, "
    "gaps and slippage can make realized risk higher. Stop/target references are ATR-based "
    "illustrations, not guaranteed execution prices."
)

st.subheader("Price history")
frame = history[choice]
st.line_chart(frame["Close"].tail(90), height=260)
st.caption(
    "Daily adjusted closing prices. The dashboard refreshes cached data every 15 minutes; "
    "that cache interval does not mean the underlying feed is real-time."
)

st.subheader("Risk rules")
st.markdown(
    f"""
    - Starting balance: **${capital:,.2f} CAD**
    - Maximum allocation to one stock: **{max_position_pct}% (${capital * max_position_pct / 100:,.2f})**
    - Risk budget per idea: **{risk_pct:.1f}% (${capital * risk_pct / 100:,.2f}) of account value**
    - No leverage, options, short selling or automatic order placement.
    - Avoid thinly traded stocks; this initial watchlist focuses on established TSX listings.
    """
)

st.caption(
    "Built as an educational screening tool, not financial advice. Past performance and technical "
    "signals do not predict future returns. Confirm all data and decisions independently."
)
