"""
OptionKing — Live Automated Trading Bot
────────────────────────────────────────
Run:  python main.py

Active strategies (4):
  S1  ORB Breakout      — 1h candle, first-candle bias, 83% WR
  S2  VWAP Reclaim      — 1h candle, EMA pullback recovery, 83-88% WR
  S3  First-Hour Range  — 1h candle, bias + breakout, 88-91% WR
  S10 EMA Scalp         — 5-min candle, VWAP + RSI + body, 100% WR

Instruments: NIFTY (65 Rs/pt) | BANKNIFTY (30 Rs/pt)
Hard limits: max 2 trades/day, 3% daily loss halt, square-off at 15:20
"""
import logging
import time
from datetime import datetime
from typing import Optional

import config
import risk_manager
import order_manager
from strategies import ALL_STRATEGIES

# ── Logging ───────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s — %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(
            f"logs/optionking_{datetime.today().strftime('%Y%m%d')}.log"
        ),
    ],
)
logger = logging.getLogger("optionking.main")

SCAN_INTERVAL_SEC = 60   # scan every 60 seconds


def run():
    logger.info("=" * 65)
    logger.info("  OptionKing Live Bot — 4 Active Strategies")
    logger.info("  Strategies   : %s", [s.name for s in ALL_STRATEGIES])
    logger.info("  Instruments  : %s", list(config.INSTRUMENTS.keys()))
    logger.info("  Lot sizes    : Nifty=%d  BankNifty=%d",
                config.INSTRUMENTS["NIFTY"]["lot_size"],
                config.INSTRUMENTS["BANKNIFTY"]["lot_size"])
    logger.info("  Capital      : ₹%s", f"{config.CAPITAL_INR:,}")
    logger.info("  Max trades/day: %d  |  Max daily loss: %.1f%%",
                config.MAX_TRADES_PER_DAY, config.MAX_DAILY_LOSS_PCT)
    logger.info("=" * 65)

    risk_manager.reset_daily()
    squaredoff_today = False

    while True:
        now     = datetime.now()
        now_str = now.strftime("%H:%M:%S")

        # ── New day reset ──────────────────────────────────────────────────
        if now.strftime("%H:%M") == "09:00" and squaredoff_today:
            risk_manager.reset_daily()
            squaredoff_today = False
            logger.info("New trading day — daily counters reset.")

        # ── End-of-day square-off ──────────────────────────────────────────
        if risk_manager.is_squareoff_time() and not squaredoff_today:
            logger.info("[%s] Square-off time — exiting all open positions.", now_str)
            order_manager.exit_all(reason="squareoff")
            squaredoff_today = True

        if squaredoff_today:
            time.sleep(60)
            continue

        # ── Outside market hours ───────────────────────────────────────────
        if not risk_manager.is_trading_time():
            logger.debug("[%s] Outside trading hours. Sleeping.", now_str)
            time.sleep(30)
            continue

        # ── Daily loss halt ────────────────────────────────────────────────
        if risk_manager.is_halted():
            logger.warning("[%s] Bot HALTED — daily loss limit hit. Monitoring exits only.", now_str)
            risk_manager.check_positions()
            time.sleep(SCAN_INTERVAL_SEC)
            continue

        # ── Max trades/day reached ─────────────────────────────────────────
        if risk_manager.trades_today() >= config.MAX_TRADES_PER_DAY:
            logger.info("[%s] Max %d trades reached today. Monitoring exits only.",
                        now_str, config.MAX_TRADES_PER_DAY)
            risk_manager.check_positions()
            _check_forced_exits()
            time.sleep(SCAN_INTERVAL_SEC)
            continue

        # ── Monitor open positions (SL / Target / Force exit) ──────────────
        risk_manager.check_positions()
        _check_forced_exits()

        # ── Run all 4 strategies ───────────────────────────────────────────
        for strategy in ALL_STRATEGIES:
            for instrument in config.INSTRUMENTS:
                try:
                    signal = strategy.get_signal(instrument)
                    if signal is None:
                        continue

                    logger.info("[%s] *** SIGNAL: %s | %s ***",
                                now_str, strategy.name, instrument)

                    pos = order_manager.enter_trade(signal)
                    if pos:
                        risk_manager.record_trade_opened()
                        logger.info("[%s] Trade opened: %s %s qty=%d",
                                    now_str, pos.tradingsymbol, pos.option_type, pos.quantity)

                except Exception as exc:
                    logger.exception("Error in %s for %s: %s", strategy.name, instrument, exc)

        time.sleep(SCAN_INTERVAL_SEC)


def _check_forced_exits():
    """Exit positions whose strategy-specific force-exit time has passed."""
    now_str = datetime.now().strftime("%H:%M")
    for pos in order_manager.open_positions():
        if now_str >= pos.force_exit_time:
            logger.info("Force exit %s at %s (rule: exit by %s)",
                        pos.tradingsymbol, now_str, pos.force_exit_time)
            if order_manager.exit_trade(pos, reason="force_exit"):
                ltp = _get_current_ltp(pos.token)
                risk_manager.record_trade_pnl(
                    pos.buy_price, ltp or pos.buy_price, pos.quantity
                )


def _get_current_ltp(token: str) -> Optional[float]:
    try:
        from auth import get_session
        api   = get_session()
        quote = api.get_quotes(exchange="NFO", token=token)
        if quote and quote.get("stat") == "Ok":
            return float(quote.get("lp", 0))
    except Exception:
        pass
    return None


if __name__ == "__main__":
    run()
