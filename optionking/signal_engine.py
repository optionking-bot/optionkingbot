"""
OptionKing Signal Engine
────────────────────────
Strategy (default — replace with your own logic):

  1. Fetch top-N strikes by Open Interest from the option chain.
  2. Determine market direction via EMA crossover on index price history.
       fast EMA > slow EMA  →  BULLISH  →  look at CE strikes
       fast EMA < slow EMA  →  BEARISH  →  look at PE strikes
  3. From the filtered strikes, pick the one:
       - Closest to ATM (within STRIKE_RANGE_ATM steps)
       - With highest OI AND volume above MIN_VOLUME
  4. Return a Signal or None if no valid setup found.
"""
import logging
from dataclasses import dataclass
from typing import Optional

import pandas as pd

import config
from market_data import get_option_chain, get_index_ltp, get_nearest_expiry

logger = logging.getLogger("optionking.signal")

# Lightweight in-memory price history for EMA calculation
_price_history: dict[str, list[float]] = {"NIFTY": [], "BANKNIFTY": []}


@dataclass
class Signal:
    instrument:     str    # "NIFTY" or "BANKNIFTY"
    option_type:    str    # "CE" or "PE"
    strike:         float
    tradingsymbol:  str
    token:          str
    ltp:            float
    expiry:         str


def evaluate(instrument: str) -> Optional[Signal]:
    """Main entry point — returns a Signal if conditions are met, else None."""
    expiry = get_nearest_expiry(instrument)
    ltp = get_index_ltp(instrument)
    if ltp is None:
        return None

    _update_price_history(instrument, ltp)

    direction = _get_direction(instrument)
    if direction is None:
        logger.info("%s: not enough price history for EMA, skipping", instrument)
        return None

    option_type = "CE" if direction == "BULLISH" else "PE"
    logger.info("%s index=%.1f  direction=%s  looking for %s", instrument, ltp, direction, option_type)

    chain = get_option_chain(instrument, expiry)
    if chain.empty:
        return None

    signal = _pick_best_strike(chain, option_type, ltp, instrument, expiry)
    return signal


# ── helpers ──────────────────────────────────────────────────────────────────

def _update_price_history(instrument: str, price: float):
    history = _price_history[instrument]
    history.append(price)
    # keep only enough bars for slow EMA
    max_bars = config.EMA_SLOW_PERIOD * 3
    if len(history) > max_bars:
        _price_history[instrument] = history[-max_bars:]


def _get_direction(instrument: str) -> Optional[str]:
    history = _price_history[instrument]
    if len(history) < config.EMA_SLOW_PERIOD:
        return None

    series = pd.Series(history)
    fast = series.ewm(span=config.EMA_FAST_PERIOD, adjust=False).mean().iloc[-1]
    slow = series.ewm(span=config.EMA_SLOW_PERIOD, adjust=False).mean().iloc[-1]

    return "BULLISH" if fast > slow else "BEARISH"


def _pick_best_strike(
    chain: pd.DataFrame,
    option_type: str,
    index_ltp: float,
    instrument: str,
    expiry: str,
) -> Optional[Signal]:
    step = 50 if instrument == "NIFTY" else 100
    atm = round(index_ltp / step) * step

    df = chain[chain["option_type"] == option_type].copy()

    # apply filters
    df = df[df["oi"] >= config.MIN_OI_THRESHOLD]
    df = df[df["volume"] >= config.MIN_VOLUME]
    df = df[df["ltp"] > 0]

    # restrict to ATM ± STRIKE_RANGE_ATM steps
    df = df[abs(df["strike"] - atm) <= config.STRIKE_RANGE_ATM * step]

    if df.empty:
        logger.info("No qualifying strikes after filters for %s %s", instrument, option_type)
        return None

    # rank by OI descending, pick top-N, then pick closest to ATM among them
    top50 = df.nlargest(config.TOP_N_STRIKES, "oi")
    best = top50.iloc[(top50["strike"] - atm).abs().argsort()].iloc[0]

    logger.info(
        "Selected: %s %s strike=%.0f ltp=%.2f OI=%.0f",
        instrument, option_type, best["strike"], best["ltp"], best["oi"],
    )

    return Signal(
        instrument=instrument,
        option_type=option_type,
        strike=best["strike"],
        tradingsymbol=best["tradingsymbol"],
        token=best["token"],
        ltp=best["ltp"],
        expiry=expiry,
    )
