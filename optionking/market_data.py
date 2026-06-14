"""
Fetches real-time index price and option chain data from Shoonya.
"""
import logging
from datetime import datetime
from typing import Optional

import pandas as pd

import config
from auth import get_session

logger = logging.getLogger("optionking.market_data")


def get_index_ltp(instrument: str) -> Optional[float]:
    """Return current Last Traded Price. Uses yfinance in paper mode."""
    if config.PAPER_TRADE:
        from candle_store import get_ltp
        return get_ltp(instrument)

    # Hardcoded NSE index tokens — searchscrip can return wrong instrument (e.g. futures)
    _INDEX_TOKENS = {
        "NIFTY":     "26000",
        "BANKNIFTY": "26009",
    }

    api   = get_session()
    token = _INDEX_TOKENS.get(instrument)
    if token is None:
        logger.error("No hardcoded token for %s", instrument)
        return None

    quote = api.get_quotes(exchange="NSE", token=token)
    if not quote or quote.get("stat") != "Ok":
        logger.error("get_quotes failed for %s", instrument)
        return None

    return float(quote["lp"])


def get_option_chain(instrument: str, expiry: str) -> pd.DataFrame:
    """
    Fetch option chain. In paper mode returns a synthetic ATM chain
    derived from yfinance spot price — no Shoonya needed.
    """
    ltp = get_index_ltp(instrument)
    if ltp is None:
        return pd.DataFrame()

    if config.PAPER_TRADE:
        # Synthetic option chain: ATM ± 5 strikes with estimated premiums
        info  = config.INSTRUMENTS[instrument]
        step  = info["strike_step"]
        atm   = round(ltp / step) * step
        prem_pct = info.get("premium_pct", config.PREMIUM_PCT)
        rows  = []
        for i in range(-5, 6):
            strike = atm + i * step
            prem   = round(ltp * prem_pct * max(0.3, 1 - abs(i) * 0.15), 2)
            nfo    = info["nfo_symbol"]
            for opt in ("CE", "PE"):
                rows.append({
                    "strike": float(strike), "option_type": opt,
                    "ltp": prem, "oi": 100000, "volume": 50000,
                    "token": f"PAPER_{strike}_{opt}",
                    "tradingsymbol": f"{nfo}{expiry}{int(strike)}{opt}",
                })
        df = pd.DataFrame(rows)
        df["atm"] = atm; df["ltp_index"] = ltp
        return df

    api  = get_session()
    info = config.INSTRUMENTS[instrument]
    atm  = _round_to_strike(ltp, instrument)
    step = info["strike_step"]
    n    = config.TOP_N_STRIKES // 2   # strikes on each side

    rows = []
    for offset in range(-n, n + 1):
        strike = atm + offset * step
        for opt_type in ("CE", "PE"):
            # Shoonya symbol format: NIFTY16JUN26C23200
            opt_char = "C" if opt_type == "CE" else "P"
            sym = f"{info['nfo_symbol']}{expiry}{opt_char}{int(strike)}"
            res = api.searchscrip(exchange="NFO", searchtext=sym)
            if not res or not res.get("values"):
                continue
            v = res["values"][0]
            token = v.get("token", "")
            tsym  = v.get("tsym", sym)
            # Fetch LTP
            q = api.get_quotes(exchange="NFO", token=token)
            ltp_opt = float(q.get("lp", 0)) if q and q.get("stat") == "Ok" else 0.0
            oi_opt  = float(q.get("oi", 0)) if q and q.get("stat") == "Ok" else 0.0
            rows.append({
                "strike":        float(strike),
                "option_type":   opt_type,
                "ltp":           ltp_opt,
                "oi":            oi_opt,
                "volume":        0.0,
                "token":         token,
                "tradingsymbol": tsym,
            })

    if not rows:
        logger.error("get_option_chain: no strikes found for %s %s", instrument, expiry)
        return pd.DataFrame()

    df = pd.DataFrame(rows)
    df["atm"] = atm
    df["ltp_index"] = ltp
    return df


def get_nearest_expiry(instrument: str) -> str:
    """
    Finds the nearest active expiry by querying Shoonya for available option symbols.
    Searches the next 14 days and returns the nearest date that has live options.
    Falls back to hardcoded logic if API search fails.
    Returns DDMMMYY format e.g. '16JUN26'.
    """
    from datetime import timedelta
    nfo_sym = config.INSTRUMENTS[instrument]["nfo_symbol"]
    today   = datetime.today().date()

    try:
        api = get_session()
        # Search for ATM-ish options to detect which expiry dates exist
        # For NIFTY: "232" prefix finds strikes near 23200; for BANKNIFTY: use bare symbol name
        if instrument == "NIFTY":
            search_text = f"{nfo_sym}232"
        else:
            search_text = nfo_sym  # BANKNIFTY — parse expiry from any returned option
        result = api.searchscrip(exchange="NFO", searchtext=search_text)
        if result and result.get("values"):
            from datetime import datetime as _dt
            dates = set()
            for v in result["values"]:
                tsym = v.get("tsym", "")
                # Extract date portion: e.g. NIFTY16JUN26C23200 → 16JUN26
                try:
                    # strip nfo_sym prefix, then take first 7 chars (DDMMMYY)
                    date_str = tsym[len(nfo_sym):len(nfo_sym)+7]
                    expiry_dt = _dt.strptime(date_str, "%d%b%y").date()
                    if expiry_dt > today:
                        dates.add(expiry_dt)
                except Exception:
                    continue
            if dates:
                return min(dates).strftime("%d%b%y").upper()
    except Exception as e:
        logger.warning("get_nearest_expiry API lookup failed: %s — using fallback", e)

    # Fallback: next Tuesday for NIFTY, last Tuesday of month for BANKNIFTY
    import calendar
    if instrument == "NIFTY":
        days_ahead = (1 - today.weekday()) % 7   # nearest Tuesday
        if days_ahead == 0:
            days_ahead = 7
        expiry_dt = today + timedelta(days=days_ahead)
    else:
        def last_tuesday(year, month):
            last_day = calendar.monthrange(year, month)[1]
            for d in range(last_day, 0, -1):
                if datetime(year, month, d).weekday() == 1:
                    return datetime(year, month, d).date()
        expiry_dt = last_tuesday(today.year, today.month)
        if today >= expiry_dt:
            m, y = today.month + 1, today.year
            if m > 12:
                m, y = 1, y + 1
            expiry_dt = last_tuesday(y, m)

    return expiry_dt.strftime("%d%b%y").upper()


def _round_to_strike(price: float, instrument: str) -> int:
    step = 50 if instrument == "NIFTY" else 100
    return int(round(price / step) * step)
