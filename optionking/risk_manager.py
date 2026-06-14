"""
OptionKing Risk Manager
────────────────────────
- SL / Target monitoring for all open positions
- Daily P&L tracking
- Daily loss halt
- Trade count enforcement
"""
import logging
from datetime import datetime
from typing import Optional

import config
from auth import get_session

logger = logging.getLogger("optionking.risk")

_daily_pnl:     float = 0.0
_trades_today:  int   = 0
_halted:        bool  = False


def is_halted() -> bool:
    return _halted


def trades_today() -> int:
    return _trades_today


def record_trade_opened():
    global _trades_today
    _trades_today += 1
    logger.info("Trade opened. Trades today: %d / %d", _trades_today, config.MAX_TRADES_PER_DAY)


def record_trade_pnl(buy_price: float, sell_price: float, qty: int):
    global _daily_pnl, _halted
    pnl = (sell_price - buy_price) * qty
    _daily_pnl += pnl
    logger.info("Trade PnL: ₹%.2f | Daily PnL: ₹%.2f", pnl, _daily_pnl)

    if _daily_pnl <= -config.MAX_DAILY_LOSS_INR:
        _halted = True
        logger.warning(
            "DAILY LOSS LIMIT HIT ₹%.2f / ₹%.2f — bot halted.",
            abs(_daily_pnl), config.MAX_DAILY_LOSS_INR,
        )


def check_positions():
    """Check all open positions for SL or target hit."""
    from order_manager import open_positions, exit_trade

    if _halted:
        return

    for pos in open_positions():
        if config.PAPER_TRADE:
            # In paper mode use yfinance LTP instead of Shoonya quote
            from candle_store import get_ltp
            ltp = get_ltp(pos.instrument)
            if not ltp:
                continue
            # Convert index LTP to approximate option LTP using delta
            spot_move = ltp - pos.buy_price  # rough approximation
            ltp_opt   = max(0.01, pos.buy_price + spot_move * 0.50)
        else:
            api   = get_session()
            quote = api.get_quotes(exchange="NFO", token=pos.token)
            if not quote or quote.get("stat") != "Ok":
                continue
            ltp_opt = float(quote.get("lp", 0))
            if ltp_opt <= 0:
                continue

        if ltp_opt <= pos.sl_price:
            logger.info("[%s] SL hit %s: ltp=%.2f sl=%.2f",
                        "PAPER" if config.PAPER_TRADE else "LIVE",
                        pos.tradingsymbol, ltp_opt, pos.sl_price)
            if exit_trade(pos, reason="stoploss"):
                record_trade_pnl(pos.buy_price, ltp_opt, pos.quantity)

        elif ltp_opt >= pos.target_price:
            logger.info("[%s] Target hit %s: ltp=%.2f target=%.2f",
                        "PAPER" if config.PAPER_TRADE else "LIVE",
                        pos.tradingsymbol, ltp_opt, pos.target_price)
            if exit_trade(pos, reason="target"):
                record_trade_pnl(pos.buy_price, ltp_opt, pos.quantity)


def is_squareoff_time() -> bool:
    return datetime.now().strftime("%H:%M") >= config.SQUAREOFF_TIME


def is_trading_time() -> bool:
    now = datetime.now().strftime("%H:%M")
    return config.RESUME_TIME <= now < config.SQUAREOFF_TIME


def reset_daily():
    global _daily_pnl, _trades_today, _halted
    _daily_pnl    = 0.0
    _trades_today = 0
    _halted       = False
    logger.info("Daily risk counters reset. Max loss: ₹%.0f  Max trades: %d",
                config.MAX_DAILY_LOSS_INR, config.MAX_TRADES_PER_DAY)


# ── Add squareoff time to config if missing ──────────────────────────────────
if not hasattr(config, "SQUAREOFF_TIME"):
    config.SQUAREOFF_TIME = "15:20"
if not hasattr(config, "RESUME_TIME"):
    config.RESUME_TIME = "09:15"
