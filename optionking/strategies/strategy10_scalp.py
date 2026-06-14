"""
Strategy 10 — EMA Scalp (EMA9/21 crossover + VWAP proximity + RSI filter)

Entry: EMA9 crosses EMA21 on 5-min candle, price within VWAP band, RSI not overextended.
Exit:  T1 at 25% premium (book 50%), T2 at 40% (rest), SL at 15%, force exit 14:30.
Max 3 scalps per instrument per day.
"""
import logging
from datetime import datetime
from typing import Optional

import config
from candle_store import get_candles, get_vix
from indicators import ema, vwap_series
from strategies.base import BaseStrategy, TradeSignal

logger = logging.getLogger("optionking.s10_scalp")


class ScalpStrategy(BaseStrategy):
    name = "S10_SCALP"

    def __init__(self):
        self._trades_today: dict[str, int] = {}
        self._last_date: str = ""

    def _reset_if_new_day(self):
        today = datetime.today().strftime("%Y-%m-%d")
        if today != self._last_date:
            self._trades_today.clear()
            self._last_date = today

    def check_preconditions(self, instrument: str) -> tuple[bool, str]:
        self._reset_if_new_day()
        if config.SKIP_TODAY:
            return False, "SKIP_TODAY flag set"
        now = datetime.now().strftime("%H:%M")
        if now < config.S10_START_TIME:
            return False, "Too early for scalp"
        if now > config.S10_END_TIME:
            return False, "Too late for scalp"
        count = self._trades_today.get(instrument, 0)
        if count >= config.S10_MAX_TRADES_PER_DAY:
            return False, f"Max {config.S10_MAX_TRADES_PER_DAY} scalps done today"
        return True, ""

    def get_signal(self, instrument: str) -> Optional[TradeSignal]:
        ok, reason = self.check_preconditions(instrument)
        if not ok:
            return None

        vix = get_vix()
        if vix and vix > config.S10_VIX_MAX:
            logger.info("S10 skip: VIX=%.1f > %.1f", vix, config.S10_VIX_MAX)
            return None

        df = get_candles(instrument, interval_min=5, count=50)
        if df.empty or len(df) < config.S10_EMA_SLOW + 5:
            return None

        closes = df["close"].values.astype(float)
        highs  = df["high"].values.astype(float)
        lows   = df["low"].values.astype(float)

        fast_ema = ema(df["close"], config.S10_EMA_FAST).values
        slow_ema = ema(df["close"], config.S10_EMA_SLOW).values
        vwap_vals = vwap_series(df).values
        rsi_vals  = _rsi(closes, config.S10_RSI_PERIOD)

        i = len(df) - 1
        prev_diff = fast_ema[i-1] - slow_ema[i-1]
        curr_diff = fast_ema[i]   - slow_ema[i]

        if prev_diff <= 0 and curr_diff > 0:
            direction = "up"
        elif prev_diff >= 0 and curr_diff < 0:
            direction = "down"
        else:
            return None

        spot     = closes[i]
        vwap_now = vwap_vals[i]
        rsi_now  = rsi_vals[i]

        if abs(spot - vwap_now) / vwap_now * 100 > config.S10_VWAP_BAND_PCT:
            logger.info("S10 skip: price %.1f too far from VWAP %.1f", spot, vwap_now)
            return None

        if direction == "up"   and spot < vwap_now:
            return None
        if direction == "down" and spot > vwap_now:
            return None

        if direction == "up"   and rsi_now > config.S10_RSI_MAX:
            logger.info("S10 skip: RSI %.1f overbought for CE entry", rsi_now)
            return None
        if direction == "down" and rsi_now < config.S10_RSI_MIN:
            logger.info("S10 skip: RSI %.1f oversold for PE entry", rsi_now)
            return None

        opt_type = "CE" if direction == "up" else "PE"
        self._trades_today[instrument] = self._trades_today.get(instrument, 0) + 1

        logger.info("S10 Scalp signal %s: %s | VWAP=%.1f RSI=%.1f EMA9=%.1f EMA21=%.1f",
                    instrument, opt_type, vwap_now, rsi_now, fast_ema[i], slow_ema[i])

        return TradeSignal(
            instrument=instrument,
            option_type=opt_type,
            strike_offset=0,
            strategy_name=self.name,
            sl_pct=config.S10_SL_PCT,
            target_pct=config.S10_T1_PCT,
            force_exit_time=config.S10_FORCE_EXIT_TIME,
            t1_book_pct=config.S10_T1_BOOK_PCT,
        )


def _rsi(closes, period=14):
    import numpy as np
    n = len(closes)
    rsi = np.full(n, 50.0)
    if n <= period:
        return rsi
    deltas = np.diff(closes)
    gains  = np.where(deltas > 0, deltas, 0.0)
    losses = np.where(deltas < 0, -deltas, 0.0)
    avg_g  = gains[:period].mean()
    avg_l  = losses[:period].mean()
    for i in range(period, n - 1):
        avg_g = (avg_g * (period - 1) + gains[i]) / period
        avg_l = (avg_l * (period - 1) + losses[i]) / period
        rs = avg_g / avg_l if avg_l > 0 else 100.0
        rsi[i + 1] = 100.0 - 100.0 / (1.0 + rs)
    return rsi
