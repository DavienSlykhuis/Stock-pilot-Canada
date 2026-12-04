

"""
STOCK PILOT — Canadian stock scanner
Uses Yahoo Finance 1-minute intraday quotes.
Research tool only. It does not connect to Wealthsimple or place trades.
"""

import math
import pandas as pd
import streamlit as st
import yfinance as yf
from streamlit_autorefresh import st_autorefresh

st.set_page_config(page_title="STOCK PILOT", page_icon="📈", layout="wide")

st_autorefresh(interval=30_000, key="stock_pilot_live_refresh")

UNIVERSE = {
    "Energy": ["CNQ.TO", "SU.TO", "CVE.TO", "IMO.TO", "WCP.TO"],
    "Banks": ["RY.TO", "TD.TO", "BNS.TO", "BMO.TO", "CM.TO"],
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

ACTION_ORDER = {
    "BUY CANDIDATE": 0,
    "WAIT": 1,
    "SELL CHECK": 2,
    "SKIP": 3,
}


def rsi(series, period=14):
    change = series.diff()
    up = change.clip(lower=0).ewm(
        alpha=1 / period, adjust=False
    ).mean()
    down = (-change.clip(upper=0)).ewm(
        alpha=1 / period, adjust=False
    ).mean()
    relative = up / down.replace(0, float("nan"))
    return 100 - (100 / (1 + relative))


@st.cache_data(ttl=25, show_spinner=False)
def get_live_quotes(tickers):
    """Fetch latest available 1-minute Yahoo Finance intraday bars."""
    quotes = {}

    try:
        raw = yf.download(
            tickers=list(tickers),
            period="1d",
            interval="1m",
            auto_adjust=False,
            group_by="ticker",
            progress=False,
            threads=True,
            prepost=False,
        )
    except Exception:
        return quotes

    if raw is None or raw.empty:
        return quotes

    for ticker in tickers:
        try:
            if isinstance(raw.columns, pd.MultiIndex):
                frame = raw[ticker].copy()
            else:
                frame = raw.copy()

            frame = frame.dropna(subset=["Close"])

            if frame.empty:
                continue

            last = frame.iloc[-1]
            stamp = pd.Timestamp(frame.index[-1])

            if stamp.tzinfo is None:
                stamp = stamp.tz_localize("America/Toronto")

            stamp_utc = stamp.tz_convert("UTC")

            age_seconds = max(
                0,
                (
                    pd.Timestamp.now(tz="UTC") - stamp_utc
                ).total_seconds(),
            )

            quotes[ticker] = {
                "price": float(last["Close"]),
                "timestamp": stamp,
                "age_seconds": age_seconds,
                "fresh": age_seconds <= 180,
            }

        except Exception:
            continue

    return quotes


@st.cache_data(ttl=900, show_spinner=False)
def get_prices(tickers):
    """Fetch daily historical data for technical indicators."""
    raw = yf.download(
        tickers=list(tickers),
        period="9mo",
        interval="1d",
        auto_adjust=True,
        group_by="ticker",
        progress=False,
        threads=True,
    )

    found = {}

    if raw is None or raw.empty:
        return found

    for ticker in tickers:
        try:
            if isinstance(raw.columns, pd.MultiIndex):
                frame = raw[ticker].copy()
            else:
                frame = raw.copy()

            frame = frame.dropna(subset=["Close"])

            if len(frame) >= 55:
                found[ticker] = frame

        except Exception:
            continue

    return found


def check_stock(
    ticker,
    frame,
    cash,
    max_position_pct,
    risk_pct,
    live_quote=None,
):
    close = frame["Close"].dropna()
    volume = frame["Volume"].fillna(0)

    if len(close) < 55:
        return None

    average_20 = close.rolling(20).mean()
    average_50 = close.rolling(50).mean()
    momentum = rsi(close)

    fast_line = (
        close.ewm(span=12, adjust=False).mean()
        - close.ewm(span=26, adjust=False).mean()
    )

    slow_line = fast_line.ewm(
        span=9, adjust=False
    ).mean()

    true_range = pd.concat(
        [
            frame["High"] - frame["Low"],
            (frame["High"] - close.shift()).abs(),
            (frame["Low"] - close.shift()).abs(),
        ],
        axis=1,
    ).max(axis=1)

    average_move = true_range.rolling(14).mean()

    daily_close = float(close.iloc[-1])

    price = (
        float(live_quote["price"])
        if live_quote
        else daily_close
    )

    avg20 = float(average_20.iloc[-1])
    avg50 = float(average_50.iloc[-1])
    rsi_now = float(momentum.iloc[-1])
    fast_now = float(fast_line.iloc[-1])
    slow_now = float(slow_line.iloc[-1])

    move = (
        float(average_move.iloc[-1])
        if pd.notna(average_move.iloc[-1])
        else price * 0.03
    )

    # BUY ENTRY:
    # Previous 20 completed daily candles' highest high,
    # plus a 0.1 ATR buffer to define a breakout level.
    prior_highs = frame["High"].shift(1).rolling(20).max()
    resistance = float(prior_highs.iloc[-1])

    entry_price = resistance + (0.1 * move)

    # Stop and target are calculated from the entry price,
    # not from the current market price.
    stop_price = max(0.01, entry_price - (2 * move))
    target_price = entry_price + (3 * move)

    if price >= entry_price:
        entry_status = "TRIGGER REACHED — VERIFY"
    else:
        entry_status = "WAIT FOR ENTRY PRICE"

    average_volume = float(
        volume.rolling(20).mean().iloc[-1]
    )

    today_volume = float(volume.iloc[-1])

    volume_ratio = (
        today_volume / average_volume
        if average_volume > 0
        else 0
    )

    checks = [
        ("Price is above its recent average", price > avg20),
        ("Recent trend is moving up", avg20 > avg50),
        ("Price momentum is positive", fast_now > slow_now),
        ("Price is not running too hot", 45 <= rsi_now <= 68),
        (
            "Trading activity is normal or stronger",
            volume_ratio >= 1.0,
        ),
    ]

    score = sum(1 for _, passed in checks if passed)

    if price < avg20 and fast_now < slow_now:
        action = "SELL CHECK"
        meaning = (
            "The price is weakening. If you own it, "
            "review whether to sell."
        )

    elif score >= 4 and price > avg50 and rsi_now < 70:
        action = "BUY CANDIDATE"
        meaning = (
            "It passed most checks. Watch the buy entry "
            "level and research further before buying."
        )

    elif score <= 1:
        action = "SKIP"
        meaning = (
            "Too many checks are failing. "
            "Leave it alone for now."
        )

    else:
        action = "WAIT"
        meaning = (
            "Not strong enough yet. "
            "Wait and check again later."
        )

    risk_dollars = cash * (risk_pct / 100)
    max_dollars = cash * (max_position_pct / 100)

    risk_per_share = max(entry_price - stop_price, 0.01)

    units_for_risk = risk_dollars / risk_per_share
    units_for_budget = max_dollars / entry_price

    units = max(
        0.0,
        min(units_for_risk, units_for_budget),
    )

    position_cost = units * entry_price
    estimated_loss = units * risk_per_share

    if units <= 0:
        affordability = "No amount fits the current limits"
    elif units >= 1:
        affordability = f"{units:.3f} shares"
    else:
        affordability = f"{units:.3f} of a share"

    simple_checks = [
        ("PASS: " if passed else "FAIL: ") + label
        for label, passed in checks
    ]

    return {
        "Ticker": ticker,
        "Stock": NAMES.get(ticker, ticker),
        "Sector": next(
            (
                sector
                for sector, symbols in UNIVERSE.items()
                if ticker in symbols
            ),
            "",
        ),
        "Price": price,
        "Daily close": daily_close,
        "Quote time": (
            live_quote["timestamp"].strftime("%I:%M:%S %p ET")
            if live_quote
            else "Unavailable"
        ),
        "Quote status": (
            "LIVE 1-MIN"
            if live_quote["fresh"]
            else "STALE"
        ) if live_quote else "UNAVAILABLE",
        "Action": action,
        "Checks passed": f"{score}/5",
        "Entry": entry_price,
        "Entry status": entry_status,
        "Resistance": resistance,
        "Shares": units,
        "Share estimate": affordability,
        "Stop": stop_price,
        "Target": target_price,
        "Position cost": position_cost,
        "Estimated loss": estimated_loss,
        "Meaning": meaning,
        "Checks": simple_checks,
    }


# --------------------------------------------------
# DASHBOARD
# --------------------------------------------------

st.title("📈 STOCK PILOT")

st.caption(
    "Canadian stock scanner • TSX stocks • CAD • "
    "Maximum stock price: $100"
)

with st.sidebar:
    st.header("Your money")

    cash = st.number_input(
        "How much money do you have? (CAD)",
        min_value=100.0,
        value=500.0,
        step=50.0,
    )

    max_position_pct = st.slider(
        "Most to put into one stock",
        5,
        40,
        20,
        5,
    )

    risk_choice = st.selectbox(
        "How cautious should it be?",
        ["Careful", "Balanced", "Aggressive"],
        index=1,
    )

    risk_pct = {
        "Careful": 0.5,
        "Balanced": 1.0,
        "Aggressive": 1.5,
    }[risk_choice]

    sectors = st.multiselect(
        "Stocks to check",
        list(UNIVERSE.keys()),
        default=list(UNIVERSE.keys()),
    )

    refresh = st.button(
        "Check stocks again",
        use_container_width=True,
    )

    st.caption(
        "Yahoo Finance 1-minute intraday quotes. "
        "Dashboard refreshes about every 30 seconds. "
        "This is not a tick-by-tick exchange feed."
    )


if refresh:
    st.cache_data.clear()


tickers = [
    ticker
    for sector in sectors
    for ticker in UNIVERSE[sector]
]

if not tickers:
    st.info("Choose at least one group of stocks.")
    st.stop()


with st.spinner(
    "Loading daily indicators and current intraday quotes..."
):
    history = get_prices(tuple(tickers))
    live_quotes = get_live_quotes(tuple(tickers))


rows = []

for ticker, frame in history.items():
    result = check_stock(
        ticker,
        frame,
        cash,
        max_position_pct,
        risk_pct,
        live_quotes.get(ticker),
    )

    if result:
        rows.append(result)


if not rows:
    st.error(
        "No stock prices came back. "
        "Tap Check stocks again or try later."
    )
    st.stop()


data = pd.DataFrame(rows)

MAX_STOCK_PRICE = 100.00

data = data[
    data["Price"] <= MAX_STOCK_PRICE
].copy()


if data.empty:
    st.warning(
        "No selected stocks are currently priced at "
        "$100 CAD or less."
    )
    st.stop()


data["Sort"] = data["Action"].map(ACTION_ORDER)

data = data.sort_values(
    ["Sort", "Checks passed"],
    ascending=[True, False],
).reset_index(drop=True)


buy_count = int(
    (data["Action"] == "BUY CANDIDATE").sum()
)

c1, c2, c3 = st.columns(3)

c1.metric(
    "Money in your account",
    f"${cash:,.0f} CAD",
)

c2.metric(
    "Limit for one stock",
    f"${cash * max_position_pct / 100:,.0f} CAD",
)

c3.metric(
    "Stocks worth a closer look",
    buy_count,
)


st.divider()

st.subheader("What should I look at?")

if buy_count:
    st.success(
        f"{buy_count} stock(s) passed most checks. "
        "Research them before buying."
    )
else:
    st.info(
        "Nothing passed enough checks. "
        "Don't force a buy. Check again later."
    )


simple_table = data[
    [
        "Stock",
        "Ticker",
        "Price",
        "Entry",
        "Entry status",
        "Quote status",
        "Quote time",
        "Action",
        "Checks passed",
        "Share estimate",
        "Position cost",
    ]
].copy()


st.dataframe(
    simple_table.style.format(
        {
            "Price": "${:.2f}",
            "Entry": "${:.2f}",
            "Position cost": "${:.2f}",
        }
    ),
    use_container_width=True,
    hide_index=True,
    column_config={
        "Stock": "Company",
        "Ticker": "Code",
        "Price": "Current quote (CAD)",
        "Entry": "BUY ENTRY (CAD)",
        "Entry status": "Entry status",
        "Quote status": "Quote freshness",
        "Quote time": "Last quote time",
        "Action": "What to do",
        "Checks passed": "Checks passed",
        "Share estimate": "Estimated amount of a share",
        "Position cost": "Estimated dollars to invest",
    },
)


st.caption(
    "BUY CANDIDATE means look closer, not buy automatically. "
    "WAIT means wait. SELL CHECK means review a stock you own. "
    "SKIP means leave it alone."
)


st.divider()

st.subheader("Look at one stock")

choice = st.selectbox(
    "Choose a company",
    data["Ticker"].tolist(),
    format_func=lambda symbol: (
        f"{NAMES.get(symbol, symbol)} ({symbol})"
    ),
)

picked = data[
    data["Ticker"] == choice
].iloc[0]


st.markdown(f"### {picked['Stock']}")

action = picked["Action"]

if action == "BUY CANDIDATE":
    st.success(
        f"**{action}** — {picked['Meaning']}"
    )
elif action == "WAIT":
    st.info(
        f"**{action}** — {picked['Meaning']}"
    )
else:
    st.warning(
        f"**{action}** — {picked['Meaning']}"
    )


p1, p2, p3 = st.columns(3)

p1.metric(
    "Current quote",
    f"${picked['Price']:.2f} CAD",
)

p2.metric(
    "Checks passed",
    picked["Checks passed"],
)

p3.metric(
    "Estimated amount",
    picked["Share estimate"],
)


st.caption(
    f"Quote status: {picked['Quote status']} • "
    f"Last intraday bar: {picked['Quote time']} • "
    f"Previous daily close: ${picked['Daily close']:.2f} CAD"
)


st.markdown("#### Your buy setup")

e1, e2, e3 = st.columns(3)

e1.metric(
    "BUY ENTRY PRICE",
    f"${picked['Entry']:.2f} CAD",
)

e2.metric(
    "Current price",
    f"${picked['Price']:.2f} CAD",
)

e3.metric(
    "Entry status",
    picked["Entry status"],
)

st.caption(
    f"Recent resistance: ${picked['Resistance']:.2f} CAD. "
    "The entry is set slightly above the previous 20-session high."
)


if picked["Price"] >= picked["Entry"]:
    st.warning(
        "The price has reached or passed the entry trigger. "
        "Don't chase it automatically. Check the chart and "
        "confirm the breakout before considering a trade."
    )
else:
    st.info(
        f"Watch for a move to ${picked['Entry']:.2f} CAD. "
        "The price is currently below the entry trigger."
    )


st.write(
    f"**Estimated position cost at entry: "
    f"${picked['Position cost']:.2f} CAD**"
)

st.write(
    f"**Estimated shares: {picked['Shares']:.4f}**"
)

st.write(
    f"**Estimated loss at stop: "
    f"${picked['Estimated loss']:.2f} CAD**"
)

st.caption(
    "Share amounts are estimates. Confirm fractional-share "
    "availability with Wealthsimple before placing an order."
)


st.markdown("#### Stop and target guideposts")

q1, q2, q3 = st.columns(3)

q1.metric(
    "Buy entry",
    f"${picked['Entry']:.2f}",
)

q2.metric(
    "Stop guidepost",
    f"${picked['Stop']:.2f}",
)

q3.metric(
    "Target guidepost",
    f"${picked['Target']:.2f}",
)

st.caption(
    "The stop is estimated at 2 ATR below entry and the target "
    "at 3 ATR above entry. These are planning levels, not "
    "guaranteed execution prices."
)


st.markdown("#### Why did it get this result?")

for line in picked["Checks"]:
    st.write(line)


st.subheader("Price over the last 3 months")

st.line_chart(
    history[choice]["Close"].tail(65),
    height=220,
)


st.divider()

with st.expander("A few things to know"):
    st.write(
        "- The scanner checks five things about recent price movement.\n"
        "- BUY ENTRY is based on the previous 20 daily highs plus "
        "a small ATR buffer.\n"
        "- A reached entry is not an automatic buy signal.\n"
        "- Current quotes come from Yahoo Finance 1-minute bars.\n"
        "- The dashboard refreshes about every 30 seconds.\n"
        "- This is not a tick-by-tick exchange feed.\n"
        "- RSI, moving averages, and the chart use daily history.\n"
        "- It does not read every company announcement.\n"
        "- It does not connect to Wealthsimple or place trades.\n"
        "- Fractional-share estimates are not a guarantee that "
        "Wealthsimple supports fractional orders for that stock.\n"
        "- Stop and target prices are estimates, not guarantees."
    )


st.caption(
    "For research and learning. Verify current prices in "
    "Wealthsimple before making any trading decision. "
    "A BUY CANDIDATE can still lose money."
)
