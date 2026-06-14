"""
OptionKing Order Manager
─────────────────────────
STRICT RULE: For directional trades — BUY always comes before SELL.
No short-selling. No selling without an open long position.

Iron Fly (Strategy 4) is a defined-risk spread:
  SELL ATM CE + SELL ATM PE + BUY wing CE + BUY wing PE
  All 4 legs placed together. Loss is capped by wings.
"""
import csv
import logging
import os
import subprocess
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

import config
from auth import get_session
from market_data import get_index_ltp, get_nearest_expiry, get_option_chain
from strategies.base import TradeSignal, IronFlySignal

logger = logging.getLogger("optionking.orders")


def _notify(title: str, message: str, sound: str = "Glass"):
    """macOS desktop notification + sound. Non-blocking."""
    try:
        script = (
            f'display notification "{message}" '
            f'with title "{title}" '
            f'sound name "{sound}"'
        )
        subprocess.Popen(["osascript", "-e", script],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass

# ── Paper trade log ───────────────────────────────────────────────────────────
_PAPER_LOG = os.path.join(os.path.dirname(__file__), "logs",
                           f"paper_{datetime.today().strftime('%Y%m%d')}.csv")

def _log_paper(action: str, symbol: str, qty: int, price: float,
               strategy: str, reason: str = "", pnl: float = 0.0):
    os.makedirs(os.path.dirname(_PAPER_LOG), exist_ok=True)
    write_header = not os.path.exists(_PAPER_LOG)
    with open(_PAPER_LOG, "a", newline="") as f:
        w = csv.writer(f)
        if write_header:
            w.writerow(["time","action","symbol","qty","price","strategy","reason","pnl"])
        w.writerow([datetime.now().strftime("%H:%M:%S"), action, symbol,
                    qty, price, strategy, reason, round(pnl, 2)])


@dataclass
class Position:
    tradingsymbol:  str
    token:          str
    instrument:     str
    option_type:    str
    strike:         float
    buy_price:      float
    quantity:       int
    buy_order_id:   str
    sl_price:       float
    target_price:   float
    strategy_name:  str
    force_exit_time: str
    notes:          str = ""
    is_open:        bool = True


@dataclass
class IronFlyPosition:
    instrument:     str
    atm_strike:     float
    wing_points:    int
    net_credit:     float        # total credit received
    max_profit:     float        # = net_credit
    profit_target:  float        # 50% of net_credit
    legs:           list = field(default_factory=list)  # list of order IDs
    is_open:        bool = True
    force_exit_time: str = "14:30"


_positions: dict[str, Position] = {}
_iron_fly: dict[str, IronFlyPosition] = {}


def open_positions() -> list[Position]:
    return [p for p in _positions.values() if p.is_open]


def open_iron_flies() -> list[IronFlyPosition]:
    return [p for p in _iron_fly.values() if p.is_open]


def has_position(tradingsymbol: str) -> bool:
    return tradingsymbol in _positions and _positions[tradingsymbol].is_open


def total_open_count() -> int:
    return len(open_positions()) + len(open_iron_flies())


# ── Directional trade entry (BUY) ────────────────────────────────────────────

def enter_trade(signal: TradeSignal) -> Optional[Position]:
    if total_open_count() >= config.MAX_OPEN_TRADES:
        logger.info("Max open trades %d reached, skipping entry", config.MAX_OPEN_TRADES)
        return None

    expiry = get_nearest_expiry(signal.instrument)
    chain  = get_option_chain(signal.instrument, expiry)
    if chain.empty:
        logger.error("Empty option chain for %s", signal.instrument)
        return None

    ltp = get_index_ltp(signal.instrument)
    if ltp is None:
        return None

    step = config.INSTRUMENTS[signal.instrument]["strike_step"]
    atm  = round(ltp / step) * step

    # strike_offset: 0=ATM, 1=ITM (one strike closer to money)
    if signal.option_type == "CE":
        target_strike = atm - signal.strike_offset * step   # lower strike = ITM for CE
    else:
        target_strike = atm + signal.strike_offset * step   # higher strike = ITM for PE

    # Find matching row in chain
    row = chain[
        (chain["option_type"] == signal.option_type) &
        (chain["strike"] == target_strike)
    ]
    if row.empty:
        # fallback to ATM
        row = chain[
            (chain["option_type"] == signal.option_type) &
            (chain["strike"] == atm)
        ]
    if row.empty:
        logger.error("Cannot find option strike for %s %s ATM=%.0f", signal.instrument, signal.option_type, atm)
        return None

    row = row.iloc[0]
    tradingsymbol = row["tradingsymbol"]
    token         = row["token"]
    option_ltp    = float(row["ltp"])

    if has_position(tradingsymbol):
        logger.info("Already holding %s", tradingsymbol)
        return None

    info = config.INSTRUMENTS[signal.instrument]
    qty  = info["lot_size"] * config.LOTS_PER_TRADE

    # Per-instrument live/paper decision:
    # global PAPER_TRADE=True forces paper for all.
    # Otherwise check instrument's live_trade flag.
    is_live = (not config.PAPER_TRADE) and info.get("live_trade", False)

    if not is_live:
        order_id = f"PAPER-{uuid.uuid4().hex[:8].upper()}"
        logger.info("[PAPER] BUY %s qty=%d price=%.2f strategy=%s orderID=%s",
                    tradingsymbol, qty, option_ltp, signal.strategy_name, order_id)
        _log_paper("BUY", tradingsymbol, qty, option_ltp, signal.strategy_name)
    else:
        api        = get_session()
        buf        = getattr(config, "LIMIT_PRICE_BUFFER", 0.02)
        raw_price  = option_ltp * (1 + buf)
        limit_price= round(round(raw_price / 0.05) * 0.05, 2)  # round UP to nearest 0.05 tick
        response   = api.place_order(
            buy_or_sell="B",
            product_type=config.PRODUCT_TYPE,
            exchange="NFO",
            tradingsymbol=tradingsymbol,
            quantity=qty,
            discloseqty=0,
            price_type=config.PRICE_TYPE,
            price=limit_price,
            trigger_price=None,
            retention="DAY",
            remarks=f"optionking_{signal.strategy_name}_entry",
        )
        if not response or response.get("stat") != "Ok":
            logger.error("BUY order failed for %s: %s", tradingsymbol, response)
            return None
        order_id = response["norenordno"]

    sl_pct     = signal.sl_pct if signal.sl_pct else 30
    tgt_pct    = signal.target_pct if signal.target_pct else 50
    sl_price   = round(option_ltp * (1 - sl_pct / 100), 2)
    tgt_price  = round(option_ltp * (1 + tgt_pct / 100), 2)

    position = Position(
        tradingsymbol=tradingsymbol,
        token=token,
        instrument=signal.instrument,
        option_type=signal.option_type,
        strike=target_strike,
        buy_price=option_ltp,
        quantity=qty,
        buy_order_id=order_id,
        sl_price=sl_price,
        target_price=tgt_price,
        strategy_name=signal.strategy_name,
        force_exit_time=signal.force_exit_time,
        notes=signal.notes,
    )
    _positions[tradingsymbol] = position

    logger.info(
        "BUY %s qty=%d price=%.2f SL=%.2f Target=%.2f [%s] OrderID=%s",
        tradingsymbol, qty, option_ltp, sl_price, tgt_price,
        signal.strategy_name, order_id,
    )
    _notify(
        f"🟢 TRADE ENTRY — {signal.strategy_name}",
        f"{tradingsymbol}  qty={qty}  @₹{option_ltp:.2f}\n"
        f"SL ₹{sl_price:.2f}  |  Target ₹{tgt_price:.2f}",
        sound="Glass",
    )
    return position


def exit_trade(position: Position, reason: str = "signal") -> bool:
    """SELL to exit an existing long — never called without a held position."""
    if not position.is_open:
        logger.warning("Tried to exit already-closed %s", position.tradingsymbol)
        return False

    info    = config.INSTRUMENTS.get(position.instrument, {})
    is_live = (not config.PAPER_TRADE) and info.get("live_trade", False)

    if not is_live:
        # Fetch actual option LTP from Shoonya for realistic paper P&L
        exit_price = position.buy_price
        try:
            api = get_session()
            q = api.get_quotes(exchange="NFO", token=position.token)
            if q and q.get("stat") == "Ok" and float(q.get("lp", 0)) > 0:
                exit_price = float(q["lp"])
        except Exception:
            pass
        pnl = (exit_price - position.buy_price) * position.quantity
        position.is_open = False
        logger.info("[PAPER] SELL %s qty=%d buy=%.2f exit=%.2f pnl=₹%.0f reason=%s",
                    position.tradingsymbol, position.quantity,
                    position.buy_price, exit_price, pnl, reason)
        _log_paper("SELL", position.tradingsymbol, position.quantity,
                   exit_price, position.strategy_name, reason, pnl)
        return True

    api = get_session()
    # Fetch current LTP for limit price
    try:
        q = api.get_quotes(exchange="NFO", token=position.token)
        exit_ltp = float(q.get("lp", position.buy_price)) if q and q.get("stat") == "Ok" else position.buy_price
    except Exception:
        exit_ltp = position.buy_price
    buf         = getattr(config, "LIMIT_PRICE_BUFFER", 0.02)
    raw_price   = exit_ltp * (1 - buf)
    limit_price = round(round(raw_price / 0.05) * 0.05, 2)  # round DOWN to nearest 0.05 tick
    response = api.place_order(
        buy_or_sell="S",
        product_type=config.PRODUCT_TYPE,
        exchange="NFO",
        tradingsymbol=position.tradingsymbol,
        quantity=position.quantity,
        discloseqty=0,
        price_type=config.PRICE_TYPE,
        price=limit_price,
        trigger_price=None,
        retention="DAY",
        remarks=f"optionking_exit_{reason}",
    )

    if not response or response.get("stat") != "Ok":
        logger.error("SELL failed for %s: %s", position.tradingsymbol, response)
        return False

    position.is_open = False
    logger.info("SELL %s qty=%d reason=%s | OrderID=%s",
                position.tradingsymbol, position.quantity, reason, response["norenordno"])

    try:
        exit_ltp = get_index_ltp(position.instrument)
        exit_price = exit_ltp * config.PREMIUM_PCT if exit_ltp else position.buy_price
        pnl = (exit_price - position.buy_price) * position.quantity
        pnl_sign = "🟢 PROFIT" if pnl >= 0 else "🔴 LOSS"
        _notify(
            f"{pnl_sign} — {position.strategy_name}",
            f"{position.tradingsymbol}  [{reason.upper()}]\n"
            f"Entry ₹{position.buy_price:.2f}  Exit ₹{exit_price:.2f}  P&L ₹{pnl:+,.0f}",
            sound="Hero" if pnl >= 0 else "Basso",
        )
    except Exception:
        pass
    return True


# ── Iron Fly entry (defined-risk spread) ────────────────────────────────────

def enter_iron_fly(signal: IronFlySignal) -> Optional[IronFlyPosition]:
    if total_open_count() >= config.MAX_OPEN_TRADES:
        logger.info("Max open trades reached, skipping iron fly")
        return None

    key = f"{signal.instrument}_IRONFLY"
    if key in _iron_fly and _iron_fly[key].is_open:
        logger.info("Iron fly already open for %s", signal.instrument)
        return None

    expiry = get_nearest_expiry(signal.instrument)
    chain  = get_option_chain(signal.instrument, expiry)
    if chain.empty:
        return None

    atm   = signal.atm_strike
    wing  = signal.wing_points
    legs  = [
        ("S", "CE", atm),          # SELL ATM CE
        ("S", "PE", atm),          # SELL ATM PE
        ("B", "CE", atm + wing),   # BUY wing CE
        ("B", "PE", atm - wing),   # BUY wing PE
    ]

    info        = config.INSTRUMENTS[signal.instrument]
    qty         = info["lot_size"] * config.LOTS_PER_TRADE
    order_ids   = []
    net_credit  = 0.0

    api = get_session()
    for side, opt_type, strike in legs:
        row = chain[(chain["option_type"] == opt_type) & (chain["strike"] == strike)]
        if row.empty:
            logger.error("Iron fly: no row for %s %s strike=%.0f", opt_type, side, strike)
            continue

        row  = row.iloc[0]
        tsym = row["tradingsymbol"]
        ltp  = float(row["ltp"])

        resp = api.place_order(
            buy_or_sell=side,
            product_type=config.PRODUCT_TYPE,
            exchange="NFO",
            tradingsymbol=tsym,
            quantity=qty,
            discloseqty=0,
            price_type=config.PRICE_TYPE,
            price=0,
            trigger_price=None,
            retention="DAY",
            remarks=f"optionking_ironfly_{side}_{opt_type}",
        )

        if resp and resp.get("stat") == "Ok":
            order_ids.append(resp["norenordno"])
            net_credit += ltp if side == "S" else -ltp
            logger.info("Iron Fly leg: %s %s strike=%.0f ltp=%.2f OrderID=%s",
                        side, tsym, strike, ltp, resp["norenordno"])
        else:
            logger.error("Iron fly leg failed: %s %s strike=%.0f — %s", side, opt_type, strike, resp)

    fly = IronFlyPosition(
        instrument=signal.instrument,
        atm_strike=atm,
        wing_points=wing,
        net_credit=net_credit * qty,
        max_profit=net_credit * qty,
        profit_target=net_credit * qty * signal.profit_target_pct / 100,
        legs=order_ids,
        force_exit_time=signal.force_exit_time,
    )
    _iron_fly[key] = fly
    logger.info("Iron Fly entered %s ATM=%.0f credit=%.2f target=%.2f",
                signal.instrument, atm, fly.net_credit, fly.profit_target)
    return fly


def exit_iron_fly(fly: IronFlyPosition, reason: str = "squareoff"):
    """Exit all iron fly legs by reversing each position."""
    if not fly.is_open:
        return
    logger.info("Exiting Iron Fly %s reason=%s", fly.instrument, reason)

    expiry = get_nearest_expiry(fly.instrument)
    chain  = get_option_chain(fly.instrument, expiry)
    if chain.empty:
        return

    info = config.INSTRUMENTS[fly.instrument]
    qty  = info["lot_size"] * config.LOTS_PER_TRADE
    atm  = fly.atm_strike
    wing = fly.wing_points

    exit_legs = [
        ("B", "CE", atm),
        ("B", "PE", atm),
        ("S", "CE", atm + wing),
        ("S", "PE", atm - wing),
    ]

    api = get_session()
    for side, opt_type, strike in exit_legs:
        row = chain[(chain["option_type"] == opt_type) & (chain["strike"] == strike)]
        if row.empty:
            continue
        tsym = row.iloc[0]["tradingsymbol"]
        api.place_order(
            buy_or_sell=side,
            product_type=config.PRODUCT_TYPE,
            exchange="NFO",
            tradingsymbol=tsym,
            quantity=qty,
            discloseqty=0,
            price_type=config.PRICE_TYPE,
            price=0,
            trigger_price=None,
            retention="DAY",
            remarks=f"optionking_ironfly_exit_{reason}",
        )

    fly.is_open = False


def exit_all(reason: str = "squareoff"):
    for pos in open_positions():
        exit_trade(pos, reason=reason)
    for fly in open_iron_flies():
        exit_iron_fly(fly, reason=reason)
