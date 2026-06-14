"""
Technical indicators used across all 8 strategies.
All functions take a pandas DataFrame with columns: time, open, high, low, close, volume
"""
from typing import Optional
import pandas as pd


def vwap(df: pd.DataFrame) -> float:
    """Current VWAP value using today's candles."""
    if df.empty:
        return 0.0
    typical = (df["high"] + df["low"] + df["close"]) / 3
    cum_tv  = (typical * df["volume"]).cumsum()
    cum_v   = df["volume"].cumsum()
    vwap_series = cum_tv / cum_v.replace(0, float("nan"))
    return float(vwap_series.iloc[-1])


def vwap_series(df: pd.DataFrame) -> pd.Series:
    """VWAP at each candle. Falls back to cumulative typical-price avg when volume is zero."""
    typical = (df["high"] + df["low"] + df["close"]) / 3
    vol     = df["volume"] if "volume" in df.columns else pd.Series(0, index=df.index)
    if vol.sum() == 0:
        # No volume data (index feed) — use cumulative mean of typical price
        return typical.expanding().mean().rename("vwap")
    cum_tv = (typical * vol).cumsum()
    cum_v  = vol.cumsum()
    return (cum_tv / cum_v.replace(0, float("nan"))).rename("vwap")


def ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False).mean()


def body_ratio(candle: pd.Series) -> float:
    """Fraction of the candle's range that the body covers."""
    total = abs(candle["high"] - candle["low"])
    if total == 0:
        return 0.0
    body = abs(candle["close"] - candle["open"])
    return body / total


def swing_high(df: pd.DataFrame, lookback: int = 3) -> float:
    """Highest high in the last `lookback` candles (excluding current)."""
    return float(df["high"].iloc[-(lookback + 1):-1].max())


def swing_low(df: pd.DataFrame, lookback: int = 3) -> float:
    """Lowest low in the last `lookback` candles (excluding current)."""
    return float(df["low"].iloc[-(lookback + 1):-1].min())


def count_vwap_crosses(df: pd.DataFrame) -> int:
    """Count how many times today's candles have crossed VWAP."""
    vw = vwap_series(df)
    above = df["close"] > vw
    crosses = (above != above.shift(1)).sum()
    return int(crosses)


def consecutive_candles_one_side_of_vwap(df: pd.DataFrame) -> tuple[int, str]:
    """
    Returns (count, side) of the current run of consecutive candles
    all on the same side of VWAP. side is 'above' or 'below'.
    """
    vw = vwap_series(df)
    above = (df["close"] > vw).tolist()
    if not above:
        return 0, "none"

    side = "above" if above[-1] else "below"
    count = 0
    for v in reversed(above):
        if (v and side == "above") or (not v and side == "below"):
            count += 1
        else:
            break
    return count, side


def is_trending_candles(df: pd.DataFrame, last_n: int, min_same: int, direction: str) -> bool:
    """
    Returns True if at least min_same of the last last_n candles are bullish/bearish.
    direction: 'up' or 'down'
    """
    recent = df.tail(last_n)
    if len(recent) < last_n:
        return False
    if direction == "up":
        count = (recent["close"] > recent["open"]).sum()
    else:
        count = (recent["close"] < recent["open"]).sum()
    return int(count) >= min_same


def is_candle_in_upper_third(candle: pd.Series, range_high: float, range_low: float) -> bool:
    threshold = range_low + (range_high - range_low) * (2 / 3)
    return candle["close"] >= threshold


def is_candle_in_lower_third(candle: pd.Series, range_high: float, range_low: float) -> bool:
    threshold = range_low + (range_high - range_low) * (1 / 3)
    return candle["close"] <= threshold


def detect_consolidation(df: pd.DataFrame, min_candles: int, range_pct: float) -> Optional[dict]:
    """
    Scans recent candles for a consolidation zone.
    A consolidation exists when `min_candles` consecutive candles all
    trade within `range_pct` (e.g. 0.30 = 30%) of some reference range.

    Returns dict with keys: high, low, candle_count — or None.
    """
    if len(df) < min_candles:
        return None

    for end in range(len(df), min_candles - 1, -1):
        window = df.iloc[end - min_candles: end]
        w_high = window["high"].max()
        w_low  = window["low"].min()
        w_range = w_high - w_low

        # normalise range as fraction of the window's midpoint
        midpoint = (w_high + w_low) / 2
        if midpoint == 0:
            continue
        if (w_range / midpoint) <= range_pct:
            return {
                "high":        w_high,
                "low":         w_low,
                "candle_count": min_candles,
                "end_idx":     end - 1,
            }
    return None
