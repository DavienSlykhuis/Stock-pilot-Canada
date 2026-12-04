"""
STOCK PILOT — simple Canadian stock scanner
Research tool only. It does not connect to Wealthsimple or place trades.
Prices come from Yahoo Finance and may be delayed or incomplete.
"""

import math
from datetime import datetime, timezone

import pandas as pd
import streamlit as st
import yfinance as yf
from streamlit_autorefresh import st_autorefresh

st.set_page_config(page_title="STOCK PILOT", page_icon="📈", layout="wide")

# Refresh the dashboard automatically. Price data is still daily data and is
# cached separately to avoid repeatedly hitting Yahoo Finance every 30 seconds.
refresh_count = st_autorefresh(interval=30_000, key="stock_pilot_auto_refresh")

UNIVERSE = {
    "Energy": ["CNQ.TO", "SU.TO", "CVE.TO", "IMO.TO", "WCP.TO"],
    "Banks": ["RY.TO", "TD.TO", "BNS.TO", "BMO.TO", "CM.TO"],
    "Mining": ["AEM.TO", "ABX.TO", "FNV.TO", "WPM.TO", "TECK-B.TO"],
    "Technology": ["SHOP.TO", "CSU.TO", "GIB-A.TO", "OTEX.TO", "KXS.TO"],
}

NAMES = {
    "CNQ.TO": "Canadian Natural Resources", "SU.TO": "Suncor Energy",
    "CVE.TO": "Cenovus Energy", "IMO.TO": "Imperial Oil",
    "WCP.TO": "Whitecap Resources", "RY.TO": "Royal Bank of Canada",
    "TD.TO": "Toronto-Dominion Bank", "BNS.TO": "Bank of Nova Scotia",
    "BMO.TO": "Bank of Montreal", "CM.TO": "CIBC",
    "AEM.TO": "Agnico Eagle Mines", "ABX.TO": "Barrick Mining",
    "FNV.TO": "Franco-Nevada", "WPM.TO": "Wheaton Precious Metals",
    "TECK-B.TO": "Teck Resources", "SHOP.TO": "Shopify",
    "CSU.TO": "Constellation Software", "GIB-A.TO": "CGI",
    "OTEX.TO": "OpenText", "KXS.TO": "Kinaxis",
}

ACTION_ORDER = {"BUY CANDIDATE": 0, "WAIT": 1, "SELL CHECK": 2, "SKIP": 3}


def rsi(series, period=14):
    change = series.diff()
    up = change.clip(lower=0).ewm(alpha=1 / period, adjust=False).mean()
    down = (-change.clip(upper=0)).ewm(alpha=1 / period, adjust=False).mean()
    relative = up / down.replace(0, float("nan"))
    return 100 - (100 / (1 + relative))


@st.cache_data(ttl=900, show_spinner=False)
def get_prices(tickers):
    raw = yf.download(
        tickers=list(tickers), period="9mo", interval="1d",
        auto_adjust=True, group_by="ticker", progress=False, threads=True
    )
    found = {}
    if raw is None or raw.empty:
        return found
    for ticker in tickers:
        try:
            frame = raw[ticker].copy() if isinstance(raw.columns, pd.MultiIndex) else raw.copy()
            frame = frame.dropna(subset=["Close"])
            if len(frame) >= 55:
                found[ticker] = frame
        except Exception:
            continue
    return found


def check_stock(ticker, frame, cash, max_position_pct, risk_pct):
    close = frame["Close"].dropna()
    volume = frame["Volume"].fillna(0)
    if len(close) < 55:
        return None

    average_20 = close.rolling(20).mean()
    average_50 = close.rolling(50).mean()
    momentum = rsi(close)
    fast_line = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
    slow_line = fast_line.ewm(span=9, adjust=False).mean()

    true_range = pd.concat([
        frame["High"] - frame["Low"],
        (frame["High"] - close.shift()).abs(),
        (frame["Low"] - close.shift()).abs()
    ], axis=1).max(axis=1)
    average_move = true_range.rolling(14).mean()

    price = float(close.iloc[-1])
    avg20 = float(average_20.iloc[-1])
    avg50 = float(average_50.iloc[-1])
    rsi_now = float(momentum.iloc[-1])
    fast_now = float(fast_line.iloc[-1])
    slow_now = float(slow_line.iloc[-1])
    move = float(average_move.iloc[-1]) if pd.notna(average_move.iloc[-1]) else price * 0.03
    average_volume = float(volume.rolling(20).mean().iloc[-1])
    today_volume = float(volume.iloc[-1])
    volume_ratio = today_volume / average_volume if average_volume > 0 else 0

    checks = []
    checks.append(("Price is above its recent average", price > avg20))
    checks.append(("Recent trend is moving up", avg20 > avg50))
    checks.append(("Price momentum is positive", fast_now > slow_now))
    checks.append(("Price is not running too hot", 45 <= rsi_now <= 68))
    checks.append(("Trading activity is normal or stronger", volume_ratio >= 1.0))
    score = sum(1 for _, passed in checks if passed)

    if price < avg20 and fast_now < slow_now:
        action = "SELL CHECK"
        meaning = "The price is weakening. If you own it, review whether to sell."
    elif score >= 4 and price > avg50 and rsi_now < 70:
        action = "BUY CANDIDATE"
        meaning = "It passed most of the checks. It is worth a closer look before buying."
    elif score <= 1:
        action = "SKIP"
        meaning = "Too many checks are failing. Leave it alone for now."
    else:
        action = "WAIT"
        meaning = "Not strong enough yet. Wait and check again later."

    stop_price = max(0.01, price - (2 * move))
    target_price = price + (3 * move)
    risk_dollars = cash * (risk_pct / 100)
    max_dollars = cash * (max_position_pct / 100)
    risk_per_share = max(price - stop_price, 0.01)
    # Whole-share sizing only: the Wealthsimple order ticket shown by the
    # user rejects decimals for this ticker. Never round up beyond either cap.
    units_for_risk = risk_dollars / risk_per_share
    units_for_budget = max_dollars / price
    units = max(0, math.floor(min(units_for_risk, units_for_budget)))
    position_cost = units * price
    estimated_loss = units * risk_per_share

    if units <= 0:
        affordability = "0 whole shares fit your limits"
        if action == "BUY CANDIDATE":
            action = "SKIP"
            meaning = "The signal passed the chart checks, but even one whole share exceeds your position or risk limit. Skip it."
    else:
        affordability = f"{units} whole share" if units == 1 else f"{units} whole shares"

    simple_checks = [("✓ " if passed else "✗ ") + label for label, passed in checks]
    return {
        "Ticker": ticker,
        "Stock": NAMES.get(ticker, ticker),
        "Sector": next((sector for sector, symbols in UNIVERSE.items() if ticker in symbols), ""),
        "Price": price,
        "Action": action,
        "Checks passed": f"{score}/5",
        "Shares": units,
        "Share estimate": affordability,
        "Stop": stop_price,
        "Target": target_price,
        "Position cost": position_cost,
        "Estimated loss": estimated_loss,
        "Meaning": meaning,
        "Checks": simple_checks,
    }


st.title("📈 STOCK PILOT")
st.caption("Your simple Canadian stock scanner • TSX stocks • Canadian dollars")

with st.sidebar:
    st.header("Your money")
    cash = st.number_input("How much money do you have? (CAD)", min_value=100.0, value=500.0, step=50.0)
    max_position_pct = st.slider("Most to put into one stock", 5, 40, 20, 5)
    risk_choice = st.selectbox("How cautious should it be?", ["Careful", "Balanced", "Aggressive"], index=1)
    risk_pct = {"Careful": 0.5, "Balanced": 1.0, "Aggressive": 1.5}[risk_choice]
    sectors = st.multiselect("Stocks to check", list(UNIVERSE.keys()), default=list(UNIVERSE.keys()))
    refresh = st.button("Check stocks again", use_container_width=True)
    st.caption("Dashboard refreshes every 30 seconds. Price data is daily and cached for up to 15 minutes; this is not a live-price feed.")

if refresh:
    st.cache_data.clear()

tickers = [ticker for sector in sectors for ticker in UNIVERSE[sector]]
if not tickers:
    st.info("Choose at least one group of stocks in the menu.")
    st.stop()

with st.spinner("Checking the latest available daily prices..."):
    history = get_prices(tuple(tickers))

rows = []
for ticker, frame in history.items():
    result = check_stock(ticker, frame, cash, max_position_pct, risk_pct)
    if result:
        rows.append(result)

if not rows:
    st.error("No stock prices came back. Tap 'Check stocks again' or try later.")
    st.stop()

data = pd.DataFrame(rows)
data["Sort"] = data["Action"].map(ACTION_ORDER)
data = data.sort_values(["Sort", "Checks passed"], ascending=[True, False]).reset_index(drop=True)

buy_count = int((data["Action"] == "BUY CANDIDATE").sum())
c1, c2, c3 = st.columns(3)
c1.metric("Money in your account", f"${cash:,.0f} CAD")
c2.metric("Limit for one stock", f"${cash * max_position_pct / 100:,.0f} CAD")
c3.metric("Stocks worth a closer look", buy_count)

st.divider()
st.subheader("What should I look at?")
if buy_count:
    st.success(f"{buy_count} stock(s) passed most of the checks. Start with the first one below.")
else:
    st.info("Nothing passed enough checks today. That's okay. Don't force a buy. Check again later.")

simple_table = data[["Stock", "Ticker", "Price", "Action", "Checks passed", "Share estimate", "Position cost"]].copy()
st.dataframe(
    simple_table.style.format({"Price": "${:.2f}"}),
    use_container_width=True,
    hide_index=True,
    column_config={
        "Stock": "Company",
        "Ticker": "Code",
        "Price": "Latest close",
        "Action": "What to do",
        "Checks passed": "Checks passed",
        "Share estimate": "Estimated amount of a share",
        "Position cost": "Estimated dollars to invest",
    },
)

st.caption("BUY CANDIDATE means 'look closer', not 'buy automatically'. WAIT means wait. SELL CHECK means review a stock you already own. SKIP means leave it alone. Position estimates use whole shares only and never round above your position or risk limits.")

st.divider()
st.subheader("Look at one stock")
choice = st.selectbox(
    "Choose a company",
    data["Ticker"].tolist(),
    format_func=lambda symbol: f"{NAMES.get(symbol, symbol)} ({symbol})"
)
picked = data[data["Ticker"] == choice].iloc[0]

st.markdown(f"### {picked['Stock']}")
action = picked["Action"]
if action == "BUY CANDIDATE":
    st.success(f"**{action}** — {picked['Meaning']}")
elif action == "WAIT":
    st.info(f"**{action}** — {picked['Meaning']}")
else:
    st.warning(f"**{action}** — {picked['Meaning']}")

p1, p2, p3 = st.columns(3)
p1.metric("Latest closing price", f"${picked['Price']:.2f} CAD")
p2.metric("Checks passed", picked["Checks passed"])
p3.metric("Estimated amount", picked["Share estimate"])

if float(picked["Position cost"]) <= 0:
    st.warning("No amount fits your current limits. Leave this one alone for now.")
else:
    st.write(f"**Estimated amount to invest: ${picked['Position cost']:.2f} CAD**")
    st.write(f"Estimated amount you would own: **{int(picked['Shares'])} whole shares**")
    st.write(f"Estimated loss if it reaches the stop: **${picked['Estimated loss']:.2f} CAD**")
    st.caption("This is a sizing estimate based on the latest daily close. Confirm the live quote and order cost in Wealthsimple before making any decision.")

st.markdown("#### Prices to keep an eye on")
q1, q2, q3 = st.columns(3)
q1.metric("Price to check before buying", f"${picked['Price']:.2f}")
q2.metric("If it falls to", f"${picked['Stop']:.2f}")
q3.metric("Possible target", f"${picked['Target']:.2f}")
st.caption("The last two prices are rough guideposts based on recent price movement. They are not promises or guaranteed sell prices.")

st.markdown("#### Why did it get this result?")
for line in picked["Checks"]:
    st.write(line)

st.subheader("Price over the last 3 months")
st.line_chart(history[choice]["Close"].tail(65), height=220)

st.divider()
with st.expander("A few things to know"):
    st.write(
        "- The scanner checks five simple things about a stock's recent price movement.\n"
        "- It uses the latest daily closing price Yahoo Finance provides. It may be delayed.\n"
        "- It does not read every company announcement or know what will happen tomorrow.\n"
        "- It does not connect to Wealthsimple or place orders. You make any trade yourself.\n"
        "- It uses whole shares only. If one whole share exceeds your position or risk limit, the stock is marked SKIP.\n"
        "- The dashboard reruns every 30 seconds, but the underlying daily price data is cached for up to 15 minutes and is not a live quote.\n"
        "- The stop and target are estimates, not guaranteed prices."
    )

st.caption("For research and learning. A BUY CANDIDATE can still lose money. Check the current quote, order eligibility, and company news in Wealthsimple before placing an order.")
