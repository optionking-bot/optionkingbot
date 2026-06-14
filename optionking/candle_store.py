"""
Fetches and caches OHLCV candle data.
  PAPER_TRADE = True  → yfinance (no Shoonya needed)
  PAPER_TRADE = False → Shoonya live feed
"""
import logging
import time
from datetime import datetime, date, timedelta
from typing import Optional

import pandas as pd

logger = logging.getLogger("optionking.candles")

# Shoonya cache
_cache: dict[str, dict[str, pd.DataFrame]] = {}
_token_cache: dict[str, str] = {}

# Hardcoded NSE index tokens — searchscrip returns wrong instrument (futures)
_NSE_INDEX_TOKENS = {
    "NIFTY":     ("NSE", "26000"),
    "BANKNIFTY": ("NSE", "26009"),
}

# yfinance ticker map
_YF_MAP = {
    "NIFTY":     "^NSEI",
    "BANKNIFTY": "^NSEBANK",
    "AXISBANK":  "AXISBANK.NS",
    "SUNPHARMA": "SUNPHARMA.NS",
    "HDFCBANK":  "HDFCBANK.NS",
}


# ── yfinance helpers ──────────────────────────────────────────────────────────
def _yf_candles(instrument: str, interval_min: int) -> pd.DataFrame:
    import yfinance as yf
    import warnings; warnings.filterwarnings("ignore")

    ticker = _YF_MAP.get(instrument)
    if not ticker:
        logger.error("No yfinance ticker for %s", instrument)
        return pd.DataFrame()

    today    = date.today()
    tomorrow = today + timedelta(days=1)
    interval = f"{interval_min}m"

    df = yf.download(ticker, start=str(today), end=str(tomorrow),
                     interval=interval, auto_adjust=True, progress=False)
    if df.empty:
        return pd.DataFrame()

    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [c[0].lower() for c in df.columns]
    else:
        df.columns = [str(c).lower() for c in df.columns]

    df.index = pd.to_datetime(df.index)
    df.index = df.index.tz_localize(None) if df.index.tzinfo else df.index
    df = df[["open", "high", "low", "close"]].dropna()
    df.index.name = "time"
    df = df.reset_index()
    df["volume"] = 0.0
    return df


def _yf_ltp(instrument: str) -> Optional[float]:
    df = _yf_candles(instrument, interval_min=1)
    if df.empty:
        # fall back to 5m
        df = _yf_candles(instrument, interval_min=5)
    if df.empty:
        return None
    return float(df["close"].iloc[-1])


# ── Shoonya helpers ───────────────────────────────────────────────────────────
def _get_token(exchange: str, search_text: str) -> Optional[str]:
    from auth import get_session
    key = f"{exchange}:{search_text}"
    if key in _token_cache:
        return _token_cache[key]
    api = get_session()
    result = api.searchscrip(exchange=exchange, searchtext=search_text)
    if not result or result.get("stat") != "Ok" or not result.get("values"):
        return None
    token = result["values"][0]["token"]
    _token_cache[key] = token
    return token


def _shoonya_candles(instrument: str, interval_min: int) -> pd.DataFrame:
    from auth import get_session
    import config
    info = config.INSTRUMENTS[instrument]

    if instrument in _NSE_INDEX_TOKENS:
        exchange, token = _NSE_INDEX_TOKENS[instrument]
    else:
        token = _get_token(info["exchange"], info["index_symbol"])
        exchange = info["exchange"]
        if not token:
            return pd.DataFrame()

    now          = datetime.now()
    market_open  = now.replace(hour=9, minute=15, second=0, microsecond=0)
    api          = get_session()
    result       = api.get_time_price_series(
        exchange=exchange, token=token,
        starttime=int(market_open.timestamp()),
        endtime=int(now.timestamp()),
        interval=str(interval_min),
    )
    if not result:
        return pd.DataFrame()

    rows = []
    for r in result:
        try:
            rows.append({
                "time":   datetime.strptime(r["time"], "%d-%m-%Y %H:%M:%S"),
                "open":   float(r["into"]),
                "high":   float(r["inth"]),
                "low":    float(r["intl"]),
                "close":  float(r["intc"]),
                "volume": float(r.get("intv", 0)),
            })
        except (KeyError, ValueError):
            continue

    if not rows:
        return pd.DataFrame()
    return pd.DataFrame(rows).sort_values("time").reset_index(drop=True)


# ── Public API ────────────────────────────────────────────────────────────────
def get_candles(instrument: str, interval_min: int = 5, count: int = 100) -> pd.DataFrame:
    """Returns today's OHLCV candles. Uses yfinance in paper mode."""
    import config
    if config.PAPER_TRADE:
        df = _yf_candles(instrument, interval_min)
        return df.tail(count) if not df.empty else df

    return _shoonya_candles(instrument, interval_min)


def get_ltp(instrument: str) -> Optional[float]:
    """Returns current price. Uses yfinance in paper mode."""
    import config
    if config.PAPER_TRADE:
        return _yf_ltp(instrument)
    from market_data import get_index_ltp
    return get_index_ltp(instrument)


def get_daily_candle(instrument: str, days_back: int = 1) -> Optional[dict]:
    """Returns previous day's OHLCV."""
    import config
    if config.PAPER_TRADE:
        import yfinance as yf, warnings
        warnings.filterwarnings("ignore")
        ticker = _YF_MAP.get(instrument)
        if not ticker:
            return None
        df = yf.download(ticker, period="5d", interval="1d",
                         auto_adjust=True, progress=False)
        if df.empty or len(df) < days_back:
            return None
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = [c[0].lower() for c in df.columns]
        else:
            df.columns = [str(c).lower() for c in df.columns]
        r = df.iloc[-(days_back)]
        return {"open": float(r["open"]), "high": float(r["high"]),
                "low":  float(r["low"]),  "close": float(r["close"]), "volume": 0.0}

    # Shoonya path
    from auth import get_session
    import config
    info  = config.INSTRUMENTS[instrument]
    token = _get_token(info["exchange"], info["index_symbol"])
    if not token:
        return None
    end_dt   = datetime.now() - timedelta(days=days_back - 1)
    start_dt = end_dt - timedelta(days=days_back + 5)
    api      = get_session()
    result   = api.get_time_price_series(
        exchange=info["exchange"], token=token,
        starttime=int(start_dt.timestamp()),
        endtime=int(end_dt.timestamp()),
        interval="D",
    )
    if not result:
        return None
    r = result[-days_back] if len(result) >= days_back else result[-1]
    return {"open": float(r["into"]), "high": float(r["inth"]),
            "low":  float(r["intl"]), "close": float(r["intc"]), "volume": 0.0}


def get_vix() -> Optional[float]:
    """Returns India VIX. Returns None in paper mode (not needed)."""
    import config
    if config.PAPER_TRADE:
        return None
    from auth import get_session
    api   = get_session()
    quote = api.get_quotes(exchange="NSE", token="26017")  # hardcoded India VIX token
    if not quote or quote.get("stat") != "Ok":
        return None
    return float(quote.get("lp", 0))
