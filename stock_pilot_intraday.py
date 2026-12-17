"""
STOCK PILOT — Intraday scanner + paper-trading engine
Canadian TSX watchlist | CAD | Research and simulation only

IMPORTANT:
- This version does NOT connect to Wealthsimple or place real orders.
- Yahoo Finance data is unofficial, may be delayed/incomplete, and is not licensed
  here for commercial redistribution.
- Paper-trade results are simulations, not evidence of future profitability.
- SQLite persistence is local to the machine/container running this app. On
  ephemeral hosting, use a persistent database before relying on trade history.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import streamlit as st
import yfinance as yf
from streamlit_autorefresh import st_autorefresh

# --------------------------------------------------
# APP SETTINGS
# --------------------------------------------------

st.set_page_config(page_title="STOCK PILOT", page_icon="📈", layout="wide")
st_autorefresh(interval=30_000, key="stock_pilot_refresh")

TZ = ZoneInfo("America/Toronto")
DB_PATH = Path("stock_pilot_paper.db")

STARTING_CASH = 500.00
RISK_PER_TRADE_PCT = 1.0          # BALANCED
MAX_POSITION_PCT = 20.0
MAX_DAILY_LOSS_PCT = 3.0
MAX_OPEN_POSITIONS = 3
MAX_STOCK_PRICE_CAD = 100.00
RELATIVE_VOLUME_MIN = 1.5
RSI_MIN, RSI_MAX = 50.0, 70.0
SLIPPAGE_PER_SIDE = 0.0005        # 5 bps estimate; stress-test this assumption
COMMISSION_PER_SIDE = 0.00        # Set to a realistic broker fee if applicable
ENTRY_WINDOW_START = time(9, 45)  # Avoid the most volatile opening minutes
LAST_NEW_ENTRY = time(14, 30)
FORCED_EXIT_TIME = time(15, 50)   # Before TSX regular close

# --------------------------------------------------
# CANADIAN WATCHLIST — retained from supplied version
# --------------------------------------------------

UNIVERSE = {
    "Energy": [
        "CNQ.TO", "SU.TO", "CVE.TO", "IMO.TO", "WCP.TO",
        "ENB.TO", "TRP.TO", "PPL.TO", "KEY.TO", "ARX.TO",
        "TOU.TO", "PEY.TO", "BIR.TO", "AAV.TO", "MEG.TO",
        "ERF.TO", "VET.TO", "CPG.TO", "ATH.TO", "PSK.TO",
    ],
    "Banks and Financials": [
        "RY.TO", "TD.TO", "BNS.TO", "BMO.TO", "CM.TO",
        "NA.TO", "MFC.TO", "SLF.TO", "GWO.TO", "POW.TO",
        "IFC.TO", "FFH.TO", "EQB.TO", "GSY.TO", "BN.TO",
        "BAM.TO", "ONEX.TO", "FSZ.TO", "FN.TO", "LB.TO",
    ],
    "Mining and Materials": [
        "AEM.TO", "ABX.TO", "FNV.TO", "WPM.TO", "TECK-B.TO",
        "K.TO", "LUG.TO", "HBM.TO", "DPM.TO", "IMG.TO",
        "OR.TO", "MAU.TO", "GMIN.TO", "NTR.TO", "LUN.TO",
        "IVN.TO", "ELD.TO", "AGI.TO", "CS.TO", "CCO.TO",
        "PAAS.TO", "SKE.TO", "ASM.TO", "VNP.TO", "NGT.TO",
    ],
    "Technology": [
        "SHOP.TO", "CSU.TO", "GIB-A.TO", "OTEX.TO", "KXS.TO",
        "CLS.TO", "MDA.TO", "HPS-A.TO", "FTG.TO", "DSG.TO",
        "DCBO.TO", "ENGH.TO", "VHI.TO", "BB.TO", "LMN.TO",
    ],
    "Industrials": [
        "CP.TO", "CNR.TO", "WSP.TO", "STN.TO", "TIH.TO",
        "CAE.TO", "AC.TO", "MG.TO", "GFL.TO", "WCN.TO",
        "TFII.TO", "BDT.TO", "CTC-A.TO", "ADEN.TO", "ATS.TO",
    ],
    "Utilities": [
        "FTS.TO", "EMA.TO", "CU.TO", "AQN.TO", "H.TO",
        "BEP-UN.TO", "BIP-UN.TO", "NPI.TO", "CPX.TO", "INE.TO",
    ],
    "Telecommunications": [
        "BCE.TO", "T.TO", "RCI-B.TO", "QBR-B.TO", "SJR-B.TO",
    ],
    "Consumer Staples": [
        "L.TO", "MRU.TO", "EMP-A.TO", "SAP.TO", "ATD.TO",
        "PBH.TO", "QSR.TO", "NWC.TO", "DOL.TO", "WN.TO",
    ],
    "Consumer Discretionary": [
        "GIL.TO", "DOO.TO", "RET-A.TO", "LNF.TO", "GOOS.TO",
        "LEV.TO", "ACQ.TO", "DII-B.TO", "MTY.TO", "RCH.TO",
    ],
    "Real Estate": [
        "CAR-UN.TO", "GRT-UN.TO", "REI-UN.TO", "SRU-UN.TO",
        "HR-UN.TO", "DIR-UN.TO", "AP-UN.TO", "FCR-UN.TO",
        "NWH-UN.TO", "CHP-UN.TO",
    ],
    "Healthcare": [
        "WELL.TO", "DOC.TO", "SIA.TO", "EXE.TO", "CSH-UN.TO",
        "NHC.TO", "PRN.TO", "AND.TO",
    ],
}

# --------------------------------------------------
# DATA + INDICATORS
# --------------------------------------------------

def _extract_ticker_frame(raw: pd.DataFrame, ticker: str) -> pd.DataFrame:
    if raw is None or raw.empty:
        return pd.DataFrame()
    try:
        if isinstance(raw.columns, pd.MultiIndex):
            if ticker not in raw.columns.get_level_values(0):
                return pd.DataFrame()
            frame = raw[ticker].copy()
        else:
            frame = raw.copy()
        frame.columns = [str(c).title() for c in frame.columns]
        required = {"Open", "High", "Low", "Close", "Volume"}
        if not required.issubset(frame.columns):
            return pd.DataFrame()
        frame = frame.dropna(subset=["Open", "High", "Low", "Close"])
        frame = frame[~frame.index.duplicated(keep="last")].sort_index()
        return frame
    except Exception:
        return pd.DataFrame()


@st.cache_data(ttl=25, show_spinner=False)
def download_intraday(tickers: tuple[str, ...], interval: str, period: str):
    """Bulk-download bars. Yahoo data is not a guaranteed real-time feed."""
    if not tickers:
        return {}
    try:
        raw = yf.download(
            tickers=list(tickers),
            period=period,
            interval=interval,
            auto_adjust=False,
            group_by="ticker",
            progress=False,
            threads=True,
            prepost=False,
        )
    except Exception:
        return {}
    return {t: _extract_ticker_frame(raw, t) for t in tickers}


def add_indicators(frame: pd.DataFrame) -> pd.DataFrame:
    x = frame.copy()
    close = x["Close"].astype(float)
    high = x["High"].astype(float)
    low = x["Low"].astype(float)
    volume = x["Volume"].fillna(0).astype(float)

    x["EMA9"] = close.ewm(span=9, adjust=False).mean()
    x["EMA20"] = close.ewm(span=20, adjust=False).mean()

    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    x["RSI"] = 100 - (100 / (1 + rs))

    typical = (high + low + close) / 3
    # Intraday VWAP resets each trading date.
    if isinstance(x.index, pd.DatetimeIndex):
        dates = pd.Series(x.index.date, index=x.index)
        cumulative_pv = (typical * volume).groupby(dates).cumsum()
        cumulative_volume = volume.groupby(dates).cumsum().replace(0, np.nan)
        x["VWAP"] = cumulative_pv / cumulative_volume
    else:
        x["VWAP"] = np.nan

    previous_close = close.shift(1)
    tr = pd.concat(
        [high - low, (high - previous_close).abs(), (low - previous_close).abs()],
        axis=1,
    ).max(axis=1)
    x["ATR"] = tr.rolling(14).mean()

    # Compare the latest 5-minute bar with prior bars of the same duration.
    prior_volume_mean = volume.shift(1).rolling(20).mean()
    x["RelativeVolume"] = volume / prior_volume_mean.replace(0, np.nan)
    x["PriorBreakoutHigh"] = high.shift(1).rolling(12).max()
    return x


def market_clock():
    return datetime.now(TZ)


def is_regular_session(now: datetime) -> bool:
    return now.weekday() < 5 and time(9, 30) <= now.time() < time(16, 0)


def quote_age_seconds(index_value) -> float:
    stamp = pd.Timestamp(index_value)
    if stamp.tzinfo is None:
        stamp = stamp.tz_localize(TZ)
    return max(0.0, (pd.Timestamp.now(tz=TZ) - stamp.tz_convert(TZ)).total_seconds())


def build_signal(ticker: str, bars_1m: pd.DataFrame,
                 bars_5m: pd.DataFrame, bars_15m: pd.DataFrame):
    if min(len(bars_1m), len(bars_5m), len(bars_15m)) < 25:
        return None

    one = bars_1m.dropna(subset=["Close"])
    five = add_indicators(bars_5m.dropna(subset=["Close"]))
    fifteen = bars_15m.dropna(subset=["Close"]).copy()

    if len(five) < 25 or len(fifteen) < 25:
        return None

    last1 = one.iloc[-1]
    last5 = five.iloc[-1]
    last15 = fifteen.iloc[-1]
    price = float(last1["Close"])
    age = quote_age_seconds(one.index[-1])

    # Reject stale data rather than presenting it as a live signal.
    if age > 180 or not np.isfinite(price) or price <= 0:
        return {
            "Ticker": ticker, "Price": price, "Action": "STALE DATA",
            "Quote age (sec)": round(age), "Checks": "Quote older than 180 sec",
        }

    ema15_fast = fifteen["Close"].ewm(span=9, adjust=False).mean().iloc[-1]
    ema15_slow = fifteen["Close"].ewm(span=20, adjust=False).mean().iloc[-1]

    checks = {
        "15m trend up": float(ema15_fast) > float(ema15_slow),
        "5m price above VWAP": price > float(last5["VWAP"]) if pd.notna(last5["VWAP"]) else False,
        "5m EMA9 above EMA20": float(last5["EMA9"]) > float(last5["EMA20"]),
        "RSI 50–70": RSI_MIN <= float(last5["RSI"]) <= RSI_MAX if pd.notna(last5["RSI"]) else False,
        "Relative volume >= 1.5": float(last5["RelativeVolume"]) >= RELATIVE_VOLUME_MIN
            if pd.notna(last5["RelativeVolume"]) else False,
        "Breakout confirmed": price > float(last5["PriorBreakoutHigh"])
            if pd.notna(last5["PriorBreakoutHigh"]) else False,
    }

    passed = sum(checks.values())
    atr = float(last5["ATR"]) if pd.notna(last5["ATR"]) else np.nan
    resistance = float(last5["PriorBreakoutHigh"]) if pd.notna(last5["PriorBreakoutHigh"]) else np.nan

    if price > MAX_STOCK_PRICE_CAD:
        action = "SKIP — OVER PRICE LIMIT"
    elif passed == len(checks) and np.isfinite(atr) and atr > 0 and is_regular_session(market_clock()):
        action = "BUY CANDIDATE"
    elif passed >= 4:
        action = "WATCH"
    else:
        action = "WAIT"

    # Candidate entry is the current observed price. Simulated fill applies slippage.
    stop_distance = max(1.5 * atr, price * 0.003) if np.isfinite(atr) else np.nan
    entry = price
    stop = max(0.01, entry - stop_distance) if np.isfinite(stop_distance) else np.nan
    target = entry + 2.0 * (entry - stop) if np.isfinite(stop) else np.nan

    return {
        "Ticker": ticker,
        "Price": price,
        "Quote time": pd.Timestamp(one.index[-1]).strftime("%H:%M:%S"),
        "Quote age (sec)": round(age),
        "Action": action,
        "Checks passed": f"{passed}/6",
        "Entry": entry,
        "Stop": stop,
        "Target": target,
        "ATR (5m)": atr,
        "Relative volume": float(last5["RelativeVolume"]) if pd.notna(last5["RelativeVolume"]) else np.nan,
        "RSI (5m)": float(last5["RSI"]) if pd.notna(last5["RSI"]) else np.nan,
        "VWAP (5m)": float(last5["VWAP"]) if pd.notna(last5["VWAP"]) else np.nan,
        "Breakout high": resistance,
        "Checks": checks,
    }


# --------------------------------------------------
# PAPER TRADE DATABASE
# --------------------------------------------------

def db_connect():
    conn = sqlite3.connect(DB_PATH, timeout=20)
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def db_session():
    conn = db_connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db():
    with db_session() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticker TEXT NOT NULL,
                entry_time TEXT NOT NULL,
                entry_price REAL NOT NULL,
                quantity REAL NOT NULL,
                stop_price REAL NOT NULL,
                target_price REAL NOT NULL,
                risk_dollars REAL NOT NULL,
                entry_costs REAL NOT NULL,
                status TEXT NOT NULL,
                exit_time TEXT,
                exit_price REAL,
                exit_reason TEXT,
                pnl REAL,
                day_key TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)
        conn.execute(
            "INSERT OR IGNORE INTO settings(key, value) VALUES('starting_cash', ?)",
            (str(STARTING_CASH),),
        )


def get_starting_cash() -> float:
    with db_session() as conn:
        row = conn.execute(
            "SELECT value FROM settings WHERE key='starting_cash'"
        ).fetchone()
    return float(row["value"]) if row else STARTING_CASH


def set_starting_cash(value: float):
    with db_session() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO settings(key, value) VALUES('starting_cash', ?)",
            (str(float(value)),),
        )


def load_trades(status: str | None = None) -> pd.DataFrame:
    with db_session() as conn:
        if status:
            rows = conn.execute(
                "SELECT * FROM trades WHERE status=? ORDER BY entry_time DESC",
                (status,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM trades ORDER BY entry_time DESC"
            ).fetchall()
    return pd.DataFrame([dict(r) for r in rows])


def paper_equity(prices: dict[str, float]) -> tuple[float, float, float]:
    start = get_starting_cash()
    closed = load_trades("CLOSED")
    realized = float(closed["pnl"].fillna(0).sum()) if not closed.empty else 0.0
    opened = load_trades("OPEN")
    unrealized = 0.0
    if not opened.empty:
        for _, trade in opened.iterrows():
            mark = prices.get(trade["ticker"], trade["entry_price"])
            exit_est = mark * (1 - SLIPPAGE_PER_SIDE)
            pnl = (exit_est - trade["entry_price"]) * trade["quantity"]
            pnl -= float(trade["entry_costs"])
            pnl -= COMMISSION_PER_SIDE
            unrealized += pnl
    return start + realized + unrealized, realized, unrealized


def daily_realized_pnl() -> float:
    today = market_clock().date().isoformat()
    with db_session() as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(pnl), 0) AS total FROM trades "
            "WHERE status='CLOSED' AND day_key=?",
            (today,),
        ).fetchone()
    return float(row["total"])


def open_paper_trade(ticker: str, market_price: float, stop: float, target: float,
                     equity: float) -> str | None:
    if not all(np.isfinite(v) for v in [market_price, stop, target]):
        return "Invalid prices"
    if market_price <= stop or target <= market_price:
        return "Invalid risk/reward levels"

    now = market_clock()
    if not is_regular_session(now) or not (ENTRY_WINDOW_START <= now.time() <= LAST_NEW_ENTRY):
        return "Outside entry window"

    if daily_realized_pnl() <= -(get_starting_cash() * MAX_DAILY_LOSS_PCT / 100):
        return "Daily loss limit reached"

    opened = load_trades("OPEN")
    if not opened.empty:
        if ticker in opened["ticker"].tolist():
            return "Already holding this ticker"
        if len(opened) >= MAX_OPEN_POSITIONS:
            return "Maximum open positions reached"

    closed_today = load_trades("CLOSED")
    if not closed_today.empty and ticker in closed_today.loc[
        closed_today["day_key"] == now.date().isoformat(), "ticker"
    ].tolist():
        return "Already traded this ticker today"

    risk_per_share = market_price - stop
    risk_budget = equity * (RISK_PER_TRADE_PCT / 100)
    position_cap = equity * (MAX_POSITION_PCT / 100)
    quantity = min(risk_budget / risk_per_share, position_cap / market_price)
    if quantity <= 0:
        return "Position size is zero"

    # Conservative simulated fill: buy slightly above observed price.
    fill = market_price * (1 + SLIPPAGE_PER_SIDE)
    actual_stop_distance = max(fill - stop, 0.01)
    quantity = min(risk_budget / actual_stop_distance, position_cap / fill)
    entry_costs = fill * quantity * SLIPPAGE_PER_SIDE + COMMISSION_PER_SIDE
    day_key = now.date().isoformat()

    with db_session() as conn:
        conn.execute("""
            INSERT INTO trades(
                ticker, entry_time, entry_price, quantity, stop_price,
                target_price, risk_dollars, entry_costs, status, day_key
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?)
        """, (
            ticker, now.isoformat(), fill, quantity, stop, target,
            risk_budget, entry_costs, day_key,
        ))
    return None


def close_paper_trade(trade_id: int, raw_exit: float, reason: str):
    now = market_clock()
    with db_session() as conn:
        trade = conn.execute(
            "SELECT * FROM trades WHERE id=? AND status='OPEN'",
            (int(trade_id),),
        ).fetchone()
        if not trade:
            return
        # Conservative simulated sell fill: slightly below observed price.
        fill = max(0.01, float(raw_exit) * (1 - SLIPPAGE_PER_SIDE))
        gross = (fill - float(trade["entry_price"])) * float(trade["quantity"])
        exit_costs = fill * float(trade["quantity"]) * SLIPPAGE_PER_SIDE + COMMISSION_PER_SIDE
        pnl = gross - float(trade["entry_costs"]) - exit_costs
        conn.execute("""
            UPDATE trades SET status='CLOSED', exit_time=?, exit_price=?,
                exit_reason=?, pnl=? WHERE id=?
        """, (now.isoformat(), fill, reason, pnl, int(trade_id)))


def manage_open_trades(one_minute: dict[str, pd.DataFrame]):
    opened = load_trades("OPEN")
    if opened.empty:
        return
    now = market_clock()
    for _, trade in opened.iterrows():
        frame = one_minute.get(trade["ticker"], pd.DataFrame())
        if frame.empty:
            continue
        entry_stamp = pd.Timestamp(trade["entry_time"])
        if entry_stamp.tzinfo is None:
            entry_stamp = entry_stamp.tz_localize(TZ)
        eligible = frame[frame.index > entry_stamp]
        if eligible.empty:
            continue
        bar = eligible.iloc[-1]
        high, low, close = float(bar["High"]), float(bar["Low"]), float(bar["Close"])
        stop, target = float(trade["stop_price"]), float(trade["target_price"])

        # If both levels are touched in the same 1m bar, assume stop first.
        if low <= stop:
            close_paper_trade(int(trade["id"]), stop, "STOP LOSS")
        elif high >= target:
            close_paper_trade(int(trade["id"]), target, "PROFIT TARGET")
        elif now.time() >= FORCED_EXIT_TIME:
            close_paper_trade(int(trade["id"]), close, "END OF DAY")
        elif now.weekday() >= 5:
            close_paper_trade(int(trade["id"]), close, "SESSION CLOSED")


def record_signal_entries(signals: list[dict], equity: float):
    now = market_clock()
    if not is_regular_session(now):
        return
    for signal in signals:
        if signal.get("Action") != "BUY CANDIDATE":
            continue
        if not (ENTRY_WINDOW_START <= now.time() <= LAST_NEW_ENTRY):
            continue
        open_paper_trade(
            signal["Ticker"], float(signal["Price"]),
            float(signal["Stop"]), float(signal["Target"]), equity,
        )


# --------------------------------------------------
# USER INTERFACE
# --------------------------------------------------

init_db()

st.title("📈 STOCK PILOT")
st.caption(
    "Intraday momentum scanner • TSX • CAD • Balanced risk • "
    "Paper trading only"
)

with st.sidebar:
    st.header("Paper account")
    current_start = get_starting_cash()
    new_start = st.number_input(
        "Starting paper capital (CAD)",
        min_value=100.0, max_value=1_000_000.0,
        value=float(current_start), step=50.0,
    )
    if st.button("Save starting capital", use_container_width=True):
        set_starting_cash(new_start)
        st.success("Paper starting capital saved.")

    st.divider()
    st.subheader("Risk controls")
    st.metric("Risk per trade", f"{RISK_PER_TRADE_PCT:.1f}%")
    st.metric("Maximum position", f"{MAX_POSITION_PCT:.0f}%")
    st.metric("Daily loss lock", f"{MAX_DAILY_LOSS_PCT:.1f}%")
    st.metric("Maximum open trades", MAX_OPEN_POSITIONS)
    st.caption("Balanced profile. These limits apply to simulated trades.")

    sectors = st.multiselect(
        "Sectors to scan", list(UNIVERSE.keys()), default=list(UNIVERSE.keys())
    )
    if st.button("Refresh data now", use_container_width=True):
        st.cache_data.clear()
        st.rerun()

tickers = tuple(dict.fromkeys(
    ticker for sector in sectors for ticker in UNIVERSE[sector]
))

if not tickers:
    st.info("Choose at least one sector.")
    st.stop()

now = market_clock()
st.caption(
    f"Market clock: {now.strftime('%Y-%m-%d %H:%M:%S %Z')} • "
    f"{'Regular session' if is_regular_session(now) else 'Outside regular session'}"
)

with st.spinner(f"Downloading intraday bars for {len(tickers)} Canadian stocks..."):
    bars_1m = download_intraday(tickers, "1m", "1d")
    bars_5m = download_intraday(tickers, "5m", "5d")
    bars_15m = download_intraday(tickers, "15m", "5d")

signals = []
for ticker in tickers:
    a = bars_1m.get(ticker, pd.DataFrame())
    b = bars_5m.get(ticker, pd.DataFrame())
    c = bars_15m.get(ticker, pd.DataFrame())
    if not a.empty and not b.empty and not c.empty:
        signal = build_signal(ticker, a, b, c)
        if signal:
            signals.append(signal)

# Manage exits first, then evaluate new entries.
current_prices = {
    t: float(f["Close"].iloc[-1])
    for t, f in bars_1m.items()
    if not f.empty and pd.notna(f["Close"].iloc[-1])
}
manage_open_trades(bars_1m)

equity_before_entries, _, _ = paper_equity(current_prices)
record_signal_entries(signals, equity_before_entries)

equity, realized, unrealized = paper_equity(current_prices)
daily_pnl = daily_realized_pnl()
open_trades = load_trades("OPEN")
closed_trades = load_trades("CLOSED")

m1, m2, m3, m4 = st.columns(4)
m1.metric("Paper equity", f"${equity:,.2f} CAD")
m2.metric("Realized P&L", f"${realized:+,.2f} CAD")
m3.metric("Open P&L (estimate)", f"${unrealized:+,.2f} CAD")
m4.metric("Today's realized P&L", f"${daily_pnl:+,.2f} CAD")

st.divider()
st.subheader("Intraday scanner")

if signals:
    table = pd.DataFrame(signals)
    display_cols = [
        "Ticker", "Price", "Action", "Checks passed", "RSI (5m)",
        "Relative volume", "VWAP (5m)", "Entry", "Stop", "Target",
        "Quote age (sec)",
    ]
    available = [c for c in display_cols if c in table.columns]
    st.dataframe(
        table[available].style.format({
            "Price": "${:.2f}", "RSI (5m)": "{:.1f}",
            "Relative volume": "{:.2f}x", "VWAP (5m)": "${:.2f}",
            "Entry": "${:.2f}", "Stop": "${:.2f}", "Target": "${:.2f}",
        }),
        use_container_width=True, hide_index=True,
    )
    candidates = sum(s.get("Action") == "BUY CANDIDATE" for s in signals)
    st.write(f"**BUY CANDIDATE signals:** {candidates}")
else:
    st.warning("Insufficient intraday data returned. No signals generated.")

st.caption(
    "A BUY CANDIDATE is a rule-based research signal, not a recommendation. "
    "Signals are not proof of profitability."
)

st.divider()
st.subheader("Open paper trades")

if open_trades.empty:
    st.info("No open simulated trades.")
else:
    open_view = open_trades[[
        "ticker", "entry_time", "entry_price", "quantity",
        "stop_price", "target_price", "risk_dollars",
    ]].copy()
    st.dataframe(open_view, use_container_width=True, hide_index=True)

st.subheader("Completed paper trades")

if closed_trades.empty:
    st.info("No completed simulated trades yet.")
else:
    closed_view = closed_trades[[
        "ticker", "entry_time", "entry_price", "exit_time",
        "exit_price", "quantity", "exit_reason", "pnl",
    ]].copy()
    st.dataframe(
        closed_view.style.format({
            "entry_price": "${:.3f}", "exit_price": "${:.3f}",
            "quantity": "{:.4f}", "pnl": "${:+.2f}",
        }),
        use_container_width=True, hide_index=True,
    )

    wins = int((closed_trades["pnl"] > 0).sum())
    losses = int((closed_trades["pnl"] <= 0).sum())
    gross_wins = float(closed_trades.loc[closed_trades["pnl"] > 0, "pnl"].sum())
    gross_losses = abs(float(closed_trades.loc[closed_trades["pnl"] < 0, "pnl"].sum()))
    profit_factor = gross_wins / gross_losses if gross_losses > 0 else np.nan
    win_rate = wins / len(closed_trades) * 100

    p1, p2, p3, p4 = st.columns(4)
    p1.metric("Completed trades", len(closed_trades))
    p2.metric("Win rate", f"{win_rate:.1f}%")
    p3.metric("Winning / losing", f"{wins} / {losses}")
    p4.metric(
        "Profit factor",
        f"{profit_factor:.2f}" if np.isfinite(profit_factor) else "N/A",
    )

st.divider()
with st.expander("Strategy rules and important limitations"):
    st.markdown("""
    **Initial intraday setup (experimental):**
    - 15-minute EMA 9 above EMA 20.
    - 5-minute price above session VWAP.
    - 5-minute EMA 9 above EMA 20.
    - 5-minute RSI between 50 and 70.
    - Latest 5-minute volume at least 1.5 times the prior 20-bar average.
    - Price above the prior 12 completed 5-minute-bar highs.
    - Entry monitoring begins after 9:45 a.m. ET; no new entries after 2:30 p.m. ET.
    - Initial stop is 1.5 x 5-minute ATR below the observed entry, with a 0.3% minimum distance.
    - Initial target is 2R. Simulated stop is assumed to execute first if stop and target are both touched in one 1-minute bar.
    - Simulated fills include a 0.05% slippage assumption on each side. Adjust this to realistic observed spreads and costs.

    **Limitations to resolve before trusting results:**
    - Yahoo Finance intraday bars are not an exchange-grade guaranteed real-time feed.
    - The latest bar may be incomplete; this prototype uses the latest returned bar and can therefore produce changing signals.
    - This prototype is TSX-only. US symbols, USD/CAD conversion, US market calendars and separate market-data licensing are a later phase.
    - No robust historical backtest is included yet. This is a live paper simulator, not a validated strategy.
    - A local SQLite database may not persist on ephemeral cloud hosting.
    - Daily loss lock uses realized losses; open losses are not yet included in that lock.
    - No trailing stop is implemented in this first pass.
    - A 30-second refresh does not mean the market data itself updates every 30 seconds.
    - Verify exchange status, quote freshness, corporate actions, symbol validity and execution assumptions before interpreting results.
    """)

st.caption(
    "STOCK PILOT is a research and paper-trading tool only. "
    "It does not connect to Wealthsimple, place orders, or guarantee results."
)
