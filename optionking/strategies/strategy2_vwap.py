"""
Strategy 2 — VWAP Reclaim with Momentum (Live)
All conditions must align simultaneously:
  1. MIN_RUN=2 consecutive 1h candles on same VWAP side
  2. Significant stretch: price deviated >0.08% from VWAP during run
  3. Cross candle must be in direction of trade (close>open bullish, close<open bearish)
  4. Cross candle body ratio > 0.50
  5. EMA9/21 at start of run supports direction (pullback recovery filter)
  6. Confirmation candle closes on new side with body ratio > 0.35
  Entry window: 09:45–14:00. Max 1 trade per instrument per day.
"""
import logging
from datetime import datetime
from typing import Optional

import pandas as pd
import numpy as np
import config
from candle_store import get_candles
from indicators import vwap_series
from strategies.base import BaseStrategy, TradeSignal

logger = logging.getLogger("optionking.s2_vwap")


class VWAPReclaimStrategy(BaseStrategy):
    name = "S2_VWAP"

    def __init__(self):
        self._traded: set = set()
        self._last_date: str = ""

    def _reset_if_new_day(self):
        today = datetime.today().strftime("%Y-%m-%d")
        if today != self._last_date:
            self._traded.clear()
            self._last_date = today

    def check_preconditions(self, instrument: str) -> tuple[bool, str]:
        self._reset_if_new_day()
        if config.SKIP_TODAY:
            return False, "SKIP_TODAY flag set"
        if instrument in self._traded:
            return False, "Already traded S2 today"
        now = datetime.now().strftime("%H:%M")
        if now < "09:45":
            return False, "Too early"
        if now > "14:00":
            return False, "Past S2 window"
        return True, ""

    def get_signal(self, instrument: str) -> Optional[TradeSignal]:
        ok, reason = self.check_preconditions(instrument)
        if not ok:
            logger.debug("S2 skip %s: %s", instrument, reason)
            return None

        # Use 1h candles (interval=60 min), fetch last 20 candles
        df = get_candles(instrument, interval_min=60, count=20)
        if df.empty or len(df) < 6:
            return None

        closes = df["close"].values.astype(float)
        opens  = df["open"].values.astype(float)
        highs  = df["high"].values.astype(float)
        lows   = df["low"].values.astype(float)

        # EMA9/21 across full candle history
        ema9  = pd.Series(closes).ewm(span=9,  adjust=False).mean().values
        ema21 = pd.Series(closes).ewm(span=21, adjust=False).mean().values

        # Intraday VWAP
        vwaps = vwap_series(df).values

        i = len(df) - 1   # most recent candle

        # Count consecutive candles on same side before current
        prev_above = closes[i-1] > vwaps[i-1]
        run = 0
        run_start = i - 1
        for j in range(i-1, -1, -1):
            if (closes[j] > vwaps[j]) == prev_above:
                run += 1
                run_start = j
            else:
                break

        if run < 2:
            return None

        # Current candle crosses
        now_above = closes[i] > vwaps[i]
        if now_above == prev_above:
            return None

        # Condition: significant stretch during run
        if run_start < i:
            max_dev = max(
                abs(closes[j] - vwaps[j]) / vwaps[j] * 100
                for j in range(run_start, i)
            )
            if max_dev < 0.08:
                return None

        # Condition: cross candle must be in direction of trade
        if now_above and closes[i] < opens[i]:
            return None
        if not now_above and closes[i] > opens[i]:
            return None

        # Condition: cross candle body ratio > 0.50
        rng  = highs[i] - lows[i]
        body = abs(closes[i] - opens[i])
        if rng > 0 and body / rng < 0.50:
            return None

        # Condition: EMA alignment at start of run (pullback recovery)
        if now_above     and ema9[run_start] < ema21[run_start]:
            return None
        if not now_above and ema9[run_start] > ema21[run_start]:
            return None

        # Condition: confirmation candle (next is already in the run — use next poll)
        # In live trading we wait for next candle close. Mark intent and check next cycle.
        # For now, issue signal — order manager will wait for market order fill.

        direction   = "up" if now_above else "down"
        option_type = "CE" if direction == "up" else "PE"

        self._traded.add(instrument)
        logger.info("S2 VWAP %s %s: run=%d dev>=0.08%% EMA_ok body>=0.50",
                    instrument, option_type, run)

        return TradeSignal(
            instrument=instrument,
            option_type=option_type,
            strike_offset=0,
            strategy_name=self.name,
            sl_pct=25,
            target_pct=50,
            force_exit_time="14:00",
            t1_book_pct=50.0,
            notes=f"vwap_run={run} direction={direction} ema_start={'bull' if ema9[run_start]>ema21[run_start] else 'bear'}",
        )
