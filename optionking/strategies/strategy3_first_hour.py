"""
Strategy 3 — First-Hour Range Breakout (Live)
- First hour range = first 2 × 1h candles (9:15–11:15)
- Bias threshold: close must be in outer 30% of range (not middle)
- Min range: 60 pts (Nifty) / 120 pts (BankNifty)
- Breakout close must exceed boundary by >5% of range
- Entry cutoff: 13:00. Max 1 trade per instrument per day.
"""
import logging
from datetime import datetime
from typing import Optional

import config
from candle_store import get_candles
from strategies.base import BaseStrategy, TradeSignal

logger = logging.getLogger("optionking.s3_range")


class FirstHourBreakoutStrategy(BaseStrategy):
    name = "S3_RANGE"

    def __init__(self):
        self._fh: dict[str, dict] = {}
        self._traded: set = set()
        self._last_date: str = ""

    def _reset_if_new_day(self):
        today = datetime.today().strftime("%Y-%m-%d")
        if today != self._last_date:
            self._fh.clear()
            self._traded.clear()
            self._last_date = today

    def check_preconditions(self, instrument: str) -> tuple[bool, str]:
        self._reset_if_new_day()
        if config.SKIP_TODAY:
            return False, "SKIP_TODAY flag set"
        if instrument in self._traded:
            return False, "Already traded S3 today"
        now = datetime.now().strftime("%H:%M")
        if now < "11:15":
            return False, "First hour not complete yet"
        if now > "13:00":
            return False, "Past S3 entry window"
        return True, ""

    def get_signal(self, instrument: str) -> Optional[TradeSignal]:
        ok, reason = self.check_preconditions(instrument)
        if not ok:
            logger.debug("S3 skip %s: %s", instrument, reason)
            return None

        df = get_candles(instrument, interval_min=60, count=15)
        if df.empty or len(df) < 3:
            return None

        fh = self._get_first_hour(instrument, df)
        if fh is None:
            return None

        last = df.iloc[-1]
        c    = float(last["close"])

        # Check counter-bias invalidation before entry
        if fh["bias"] == "bullish" and c < fh["low"]:
            logger.info("S3 %s: counter-bias breakdown — skip day", instrument)
            self._traded.add(instrument)
            return None
        if fh["bias"] == "bearish" and c > fh["high"]:
            logger.info("S3 %s: counter-bias breakup — skip day", instrument)
            self._traded.add(instrument)
            return None

        poke_min = fh["range"] * 0.05   # must break by at least 5% of range

        direction = None
        if fh["bias"] == "bullish" and c > fh["high"] + poke_min:
            direction = "up"
        elif fh["bias"] == "bearish" and c < fh["low"] - poke_min:
            direction = "down"

        if direction is None:
            return None

        option_type = "CE" if direction == "up" else "PE"
        self._traded.add(instrument)
        logger.info("S3 %s %s breakout: close=%.1f fh_high=%.1f fh_low=%.1f bias=%s",
                    instrument, option_type, c, fh["high"], fh["low"], fh["bias"])

        return TradeSignal(
            instrument=instrument,
            option_type=option_type,
            strike_offset=0,
            strategy_name=self.name,
            sl_pct=30,
            target_pct=50,
            force_exit_time=config.S3_FORCE_EXIT_TIME,
            t1_book_pct=50.0,
            notes=f"bias={fh['bias']} fh_high={fh['high']:.1f} fh_low={fh['low']:.1f} range={fh['range']:.1f}",
        )

    def _get_first_hour(self, instrument: str, df) -> Optional[dict]:
        if instrument in self._fh:
            return self._fh[instrument]

        # First 2 hourly candles = 9:15 and 10:15
        fh_df = df.iloc[:2]
        fh_high = float(fh_df["high"].max())
        fh_low  = float(fh_df["low"].min())
        fh_rng  = fh_high - fh_low

        step    = config.INSTRUMENTS[instrument]["strike_step"]
        rng_min = 60 if step == 50 else 120
        if fh_rng < rng_min:
            logger.info("S3 %s FH range %.1f < %d — skip day", instrument, fh_rng, rng_min)
            self._traded.add(instrument)
            return None

        # Bias: close must be in outer 30% of range
        fh_close = float(fh_df.iloc[-1]["close"])
        mid      = (fh_high + fh_low) / 2
        thresh   = fh_rng * 0.30

        if   fh_close > mid + thresh: bias = "bullish"
        elif fh_close < mid - thresh: bias = "bearish"
        else:
            logger.info("S3 %s: middle bias (close=%.1f mid=%.1f) — skip day", instrument, fh_close, mid)
            self._traded.add(instrument)
            return None

        fh = {"high": fh_high, "low": fh_low, "range": fh_rng, "bias": bias}
        self._fh[instrument] = fh
        logger.info("S3 %s FH: high=%.1f low=%.1f range=%.1f bias=%s", instrument, fh_high, fh_low, fh_rng, bias)
        return fh
