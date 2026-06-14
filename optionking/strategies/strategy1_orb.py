"""
Strategy 1 — Opening Range Breakout (Live)
- Opening range = first 1h candle (9:15–10:15)
- First-candle bias filter: only trade in direction opening candle closed
- Range cap: Nifty 35-150 pts, BankNifty 75-200 pts
- Breakout candle body ratio > 0.40 (Nifty) / 0.52 (BankNifty)
- Entry cutoff: 13:00 (Nifty) / 12:00 (BankNifty)
- Max 1 trade per instrument per day
"""
import logging
from datetime import datetime
from typing import Optional

import config
from candle_store import get_candles
from strategies.base import BaseStrategy, TradeSignal

logger = logging.getLogger("optionking.s1_orb")


class ORBStrategy(BaseStrategy):
    name = "S1_ORB"

    def __init__(self):
        self._orb: dict[str, dict] = {}
        self._traded: set = set()
        self._last_date: str = ""

    def _reset_if_new_day(self):
        today = datetime.today().strftime("%Y-%m-%d")
        if today != self._last_date:
            self._orb.clear()
            self._traded.clear()
            self._last_date = today

    def check_preconditions(self, instrument: str) -> tuple[bool, str]:
        self._reset_if_new_day()
        if config.SKIP_TODAY:
            return False, "SKIP_TODAY flag set"
        if instrument in self._traded:
            return False, "Already traded today"
        now = datetime.now().strftime("%H:%M")
        if now < "10:15":
            return False, "ORB not complete yet (wait for 10:15)"
        cutoff = "13:00" if config.INSTRUMENTS[instrument]["strike_step"] == 50 else "12:00"
        if now > cutoff:
            return False, f"Past entry cutoff {cutoff}"
        return True, ""

    def get_signal(self, instrument: str) -> Optional[TradeSignal]:
        ok, reason = self.check_preconditions(instrument)
        if not ok:
            logger.debug("S1 skip %s: %s", instrument, reason)
            return None

        orb = self._get_orb(instrument)
        if orb is None:
            return None

        # Get 5-min candles for live breakout check
        df = get_candles(instrument, interval_min=5, count=80)
        if df.empty or len(df) < 3:
            return None

        last = df.iloc[-1]
        step = config.INSTRUMENTS[instrument]["strike_step"]
        body_min = 0.40 if step == 50 else 0.52

        # Body ratio of last candle
        rng  = last["high"] - last["low"]
        body = abs(last["close"] - last["open"])
        if rng > 0 and body / rng < body_min:
            return None

        # Breakout in bias direction only
        direction = None
        if last["close"] > orb["high"] and orb["bias"] == "up":
            direction = "up"
        elif last["close"] < orb["low"] and orb["bias"] == "down":
            direction = "down"

        if direction is None:
            return None

        option_type = "CE" if direction == "up" else "PE"
        self._traded.add(instrument)
        logger.info("S1 ORB %s %s signal: close=%.1f ORH=%.1f ORL=%.1f bias=%s",
                    instrument, option_type, last["close"], orb["high"], orb["low"], orb["bias"])

        return TradeSignal(
            instrument=instrument,
            option_type=option_type,
            strike_offset=0,
            strategy_name=self.name,
            sl_pct=config.S1_SL_PCT,
            target_pct=config.S1_SL_PCT,   # T1 = 1× risk (same as SL)
            force_exit_time=config.S1_FORCE_EXIT_TIME,
            t1_book_pct=config.S1_T1_PCT_BOOK,
            notes=f"orh={orb['high']:.1f} orl={orb['low']:.1f} range={orb['range']:.1f} bias={orb['bias']}",
        )

    def _get_orb(self, instrument: str) -> Optional[dict]:
        if instrument in self._orb:
            return self._orb[instrument]

        # Use 60-min candle: first candle of day = 9:15 candle
        df = get_candles(instrument, interval_min=60, count=10)
        if df.empty:
            return None

        first = df.iloc[0]
        orh   = float(first["high"])
        orl   = float(first["low"])
        rng   = orh - orl

        step = config.INSTRUMENTS[instrument]["strike_step"]
        rng_min = 35  if step == 50 else 75
        rng_max = 150 if step == 50 else 200

        if not (rng_min <= rng <= rng_max):
            logger.info("S1 %s OR range %.1f outside [%d, %d] — skip day", instrument, rng, rng_min, rng_max)
            self._traded.add(instrument)
            return None

        # First-candle bias
        mid  = (orh + orl) / 2
        bias = "up" if float(first["close"]) > mid else "down"

        orb = {"high": orh, "low": orl, "range": rng, "bias": bias}
        self._orb[instrument] = orb
        logger.info("S1 %s ORB: high=%.1f low=%.1f range=%.1f bias=%s", instrument, orh, orl, rng, bias)
        return orb
