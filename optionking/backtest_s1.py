"""
OptionKing — Strategy 1 ORB 15-min Backtest
─────────────────────────────────────────────
Uses yfinance to fetch historical 5-min data (last 60 days, free).
Simulates exact ORB rules from your strategy doc.

Run:  python3 backtest_s1.py
      python3 backtest_s1.py BANKNIFTY
      python3 backtest_s1.py BOTH
"""
import sys
import warnings
warnings.filterwarnings("ignore")

import yfinance as yf
import pandas as pd
import numpy as np
from datetime import datetime, timedelta

# ── Instrument settings ───────────────────────────────────────────────────────
INSTRUMENTS = {
    "NIFTY": {
        "yf_symbol":   "^NSEI",
        "vix_symbol":  "^INDIAVIX",
        "strike_step": 50,
        "range_min":   38,
        "range_max":   150,
        "lot_size":    25,
        "label":       "Nifty 50",
    },
    "BANKNIFTY": {
        "yf_symbol":   "^NSEBANK",
        "vix_symbol":  "^INDIAVIX",
        "strike_step": 100,
        "range_min":   85,
        "range_max":   330,
        "lot_size":    15,
        "label":       "Bank Nifty",
    },
}

# ── Strategy parameters (match config.py) ─────────────────────────────────────
VIX_MIN          = 12.0
VIX_MAX          = 22.0
SL_PCT           = 30       # SL = 30% of entry premium
TARGET_PCT       = 50       # Target = 50% of entry premium
T1_BOOK_FRACTION = 0.50     # book 50% at T1
FORCE_EXIT_TIME  = (15, 0)  # 3:00 PM

# ATM weekly option premium estimate: ~0.40% of spot (adjust if needed)
PREMIUM_FACTOR = 0.0040

IST = "Asia/Kolkata"


# ── Data fetch ────────────────────────────────────────────────────────────────

def _flatten_cols(df: pd.DataFrame) -> pd.DataFrame:
    """Flatten MultiIndex columns from yfinance and lowercase."""
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [c[0].lower() for c in df.columns]
    else:
        df.columns = [str(c).lower() for c in df.columns]
    return df


def fetch_5min(symbol: str) -> pd.DataFrame:
    print(f"  Downloading 5-min data for {symbol} ...")
    df = yf.download(symbol, period="60d", interval="5m", progress=False, auto_adjust=True)
    if df.empty:
        return df
    df = _flatten_cols(df)
    if df.index.tz is None:
        df.index = df.index.tz_localize("UTC").tz_convert(IST)
    else:
        df.index = df.index.tz_convert(IST)
    return df


def fetch_daily_vix() -> pd.DataFrame:
    print("  Downloading India VIX daily ...")
    vix = yf.download("^INDIAVIX", period="90d", interval="1d", progress=False, auto_adjust=True)
    if vix.empty:
        return vix
    vix = _flatten_cols(vix)
    if vix.index.tz is None:
        vix.index = vix.index.tz_localize("UTC").tz_convert(IST)
    else:
        vix.index = vix.index.tz_convert(IST)
    return vix


# ── Core simulation ───────────────────────────────────────────────────────────

def simulate_day(day_df: pd.DataFrame, vix_val: float | None, info: dict) -> dict | None:
    """
    Simulate Strategy 1 ORB on a single day's 5-min candles.
    Returns trade dict or None if no trade taken.
    """
    day = day_df.index[0].normalize()

    # ── Market session boundaries ─────────────────────────────────────────
    open_time    = day.replace(hour=9,  minute=15, second=0, microsecond=0)
    orb_end      = day.replace(hour=9,  minute=30, second=0, microsecond=0)
    force_exit_t = day.replace(hour=FORCE_EXIT_TIME[0], minute=FORCE_EXIT_TIME[1],
                               second=0, microsecond=0)

    # ── VIX filter ────────────────────────────────────────────────────────
    skip_reason = None
    if vix_val is not None:
        if not (VIX_MIN <= vix_val <= VIX_MAX):
            skip_reason = f"VIX {vix_val:.1f} outside {VIX_MIN}-{VIX_MAX}"
            return {"date": day.date(), "skipped": True, "skip_reason": skip_reason}

    # ── ORB candles: 9:15 – 9:30 ─────────────────────────────────────────
    orb_df = day_df[(day_df.index >= open_time) & (day_df.index < orb_end)]
    if len(orb_df) < 2:
        return None

    orh       = float(orb_df["high"].max())
    orl       = float(orb_df["low"].min())
    orb_range = orh - orl

    # ── Range validation ──────────────────────────────────────────────────
    if not (info["range_min"] <= orb_range <= info["range_max"]):
        return {
            "date": day.date(), "skipped": True,
            "skip_reason": f"ORB range {orb_range:.0f} outside [{info['range_min']}, {info['range_max']}]",
            "orh": orh, "orl": orl, "range": orb_range, "vix": vix_val,
        }

    # ── Look for breakout after 9:30 ─────────────────────────────────────
    entry_df = day_df[day_df.index >= orb_end].copy()
    if entry_df.empty:
        return None

    trade_base = {
        "date": day.date(), "skipped": False,
        "orh": orh, "orl": orl, "range": orb_range, "vix": vix_val,
    }

    entry_idx   = None
    direction   = None
    entry_spot  = None

    for idx, row in entry_df.iterrows():
        if idx >= force_exit_t:
            break
        # Only close breaks — wick breaks ignored (per strategy rules)
        if row["close"] > orh:
            direction  = "LONG"
            entry_spot = float(row["close"])
            entry_idx  = idx
            break
        elif row["close"] < orl:
            direction  = "SHORT"
            entry_spot = float(row["close"])
            entry_idx  = idx
            break

    if entry_idx is None:
        return {**trade_base, "result": "NO_ENTRY", "direction": "-",
                "entry_spot": None, "exit_spot": None, "exit_reason": "NO_BREAKOUT"}

    # ── Simulate exit ─────────────────────────────────────────────────────
    t1_target  = entry_spot + orb_range if direction == "LONG" else entry_spot - orb_range
    sl_spot    = orl if direction == "LONG" else orh  # back inside range = SL

    post_entry = entry_df[entry_df.index > entry_idx]

    t1_hit      = False
    swing_trail = None
    exit_spot   = entry_spot
    exit_idx    = entry_idx
    exit_reason = "FORCE_EXIT"

    for idx, row in post_entry.iterrows():
        if idx >= force_exit_t:
            exit_spot   = float(row["close"])
            exit_idx    = idx
            exit_reason = "FORCE_EXIT"
            break

        # SL: 5-min close back inside range
        if direction == "LONG" and float(row["close"]) < sl_spot:
            exit_spot   = float(row["close"])
            exit_idx    = idx
            exit_reason = "SL"
            break
        if direction == "SHORT" and float(row["close"]) > sl_spot:
            exit_spot   = float(row["close"])
            exit_idx    = idx
            exit_reason = "SL"
            break

        # T1: 1× range move
        if not t1_hit:
            if direction == "LONG"  and float(row["close"]) >= t1_target:
                t1_hit      = True
                swing_trail = float(row["low"])
            elif direction == "SHORT" and float(row["close"]) <= t1_target:
                t1_hit      = True
                swing_trail = float(row["high"])
            continue

        # T2: trail behind swing low/high after T1
        if direction == "LONG":
            swing_trail = max(swing_trail, float(row["low"]))
            if float(row["close"]) < swing_trail:
                exit_spot   = float(row["close"])
                exit_idx    = idx
                exit_reason = "T2_TRAIL"
                break
        else:
            swing_trail = min(swing_trail, float(row["high"]))
            if float(row["close"]) > swing_trail:
                exit_spot   = float(row["close"])
                exit_idx    = idx
                exit_reason = "T2_TRAIL"
                break
    else:
        # Loop exhausted without break → force exit at last candle
        if not post_entry.empty:
            exit_spot   = float(post_entry.iloc[-1]["close"])
            exit_idx    = post_entry.index[-1]
            exit_reason = "FORCE_EXIT"

    # ── P&L calculation ───────────────────────────────────────────────────
    spot_move = (exit_spot - entry_spot) if direction == "LONG" else (entry_spot - exit_spot)

    # Estimated ATM option premium at entry
    premium = round(entry_spot * PREMIUM_FACTOR, 2)

    if exit_reason == "SL":
        opt_pnl_pts = -(premium * SL_PCT / 100)
        result      = "LOSS"
    elif exit_reason in ("T2_TRAIL", "T1_TRAIL"):
        # 50% booked at T1 (50% gain), 50% trailed
        t1_gain      = premium * TARGET_PCT / 100 * T1_BOOK_FRACTION
        t2_delta_pnl = max(0.0, spot_move * 0.50 * (1 - T1_BOOK_FRACTION))
        opt_pnl_pts  = t1_gain + t2_delta_pnl
        result       = "WIN"
    else:
        # Force exit: use delta 0.5 approximation on full move
        opt_pnl_pts = spot_move * 0.50
        result      = "WIN" if spot_move > 0 else "LOSS"

    opt_pnl_rs = round(opt_pnl_pts * info["lot_size"], 2)
    duration_min = int((exit_idx - entry_idx).total_seconds() / 60) if entry_idx else 0

    return {
        **trade_base,
        "result":       result,
        "direction":    direction,
        "entry_time":   entry_idx.strftime("%H:%M") if entry_idx else "-",
        "exit_time":    exit_idx.strftime("%H:%M")  if exit_idx  else "-",
        "entry_spot":   round(entry_spot, 2),
        "exit_spot":    round(exit_spot, 2),
        "t1_hit":       t1_hit,
        "exit_reason":  exit_reason,
        "spot_move_pts": round(spot_move, 2),
        "opt_premium":  premium,
        "opt_pnl_pts":  round(opt_pnl_pts, 2),
        "opt_pnl_rs":   opt_pnl_rs,
        "duration_min": duration_min,
    }


# ── Runner ────────────────────────────────────────────────────────────────────

def run_backtest(instrument: str) -> pd.DataFrame:
    info = INSTRUMENTS[instrument]
    print(f"\n{'='*60}")
    print(f"  Backtesting Strategy 1 — ORB 15-min | {info['label']}")
    print(f"  Period: last 60 days | VIX filter: {VIX_MIN}-{VIX_MAX}")
    print(f"  ORB range: {info['range_min']}-{info['range_max']} pts")
    print(f"  SL: {SL_PCT}% premium | Target: {TARGET_PCT}% premium | Force exit: 3:00 PM")
    print(f"{'='*60}")

    price_df = fetch_5min(info["yf_symbol"])
    vix_df   = fetch_daily_vix()

    if price_df.empty:
        print(f"  ERROR: No price data for {instrument}")
        return pd.DataFrame()

    # Get unique trading days
    all_days = price_df.index.normalize().unique()
    results  = []

    for day in all_days:
        day_df = price_df[price_df.index.normalize() == day].copy()
        if len(day_df) < 5:
            continue

        # Get VIX for this day
        vix_val = None
        if not vix_df.empty:
            vix_row = vix_df[vix_df.index.normalize() <= day]
            if not vix_row.empty:
                vix_val = float(vix_row["close"].iloc[-1])

        trade = simulate_day(day_df, vix_val, info)
        if trade:
            trade["instrument"] = instrument
            results.append(trade)

    return pd.DataFrame(results)


# ── Report ────────────────────────────────────────────────────────────────────

def print_report(df: pd.DataFrame, instrument: str):
    if df.empty:
        print("No results.")
        return

    info = INSTRUMENTS[instrument]

    trades  = df[df["skipped"] == False].copy()
    skipped = df[df["skipped"] == True]
    entered = trades[trades["result"].isin(["WIN", "LOSS"])].copy()
    no_entry = trades[trades["result"] == "NO_ENTRY"]

    wins   = entered[entered["result"] == "WIN"]
    losses = entered[entered["result"] == "LOSS"]

    total_pnl  = entered["opt_pnl_rs"].sum()
    win_rate   = len(wins) / len(entered) * 100 if len(entered) > 0 else 0
    avg_win    = wins["opt_pnl_rs"].mean()   if len(wins)   > 0 else 0
    avg_loss   = losses["opt_pnl_rs"].mean() if len(losses) > 0 else 0
    rr         = abs(avg_win / avg_loss) if avg_loss != 0 else 0

    # Drawdown
    pnl_curve   = entered["opt_pnl_rs"].cumsum()
    rolling_max = pnl_curve.cummax()
    drawdown    = (pnl_curve - rolling_max)
    max_dd      = drawdown.min()

    # Streak
    results_list = entered["result"].tolist()
    max_loss_streak = 0
    cur = 0
    for r in results_list:
        cur = cur + 1 if r == "LOSS" else 0
        max_loss_streak = max(max_loss_streak, cur)

    print(f"\n{'─'*60}")
    print(f"  BACKTEST RESULTS — {info['label']}")
    print(f"{'─'*60}")
    print(f"  Days in data          : {len(df)}")
    print(f"  Days skipped (VIX/range): {len(skipped) + len(no_entry)}")
    print(f"  Trades entered        : {len(entered)}")
    print(f"    → LONG              : {len(entered[entered['direction']=='LONG'])}")
    print(f"    → SHORT             : {len(entered[entered['direction']=='SHORT'])}")
    print(f"  Wins                  : {len(wins)}")
    print(f"  Losses                : {len(losses)}")
    print(f"  Win rate              : {win_rate:.1f}%")
    print(f"  Avg win  (₹)          : ₹{avg_win:,.0f}")
    print(f"  Avg loss (₹)          : ₹{avg_loss:,.0f}")
    print(f"  R:R ratio             : {rr:.2f}")
    print(f"  Net P&L (₹)           : ₹{total_pnl:,.0f}")
    print(f"  Max drawdown          : ₹{max_dd:,.0f}")
    print(f"  Max loss streak       : {max_loss_streak} trades")
    print(f"  Lot size              : {info['lot_size']} qty/lot")
    print(f"  Premium estimate      : ~{PREMIUM_FACTOR*100:.2f}% of spot (ATM weekly)")
    print(f"{'─'*60}")

    # Exit reason breakdown
    print(f"\n  Exit reason breakdown:")
    for reason, count in entered["exit_reason"].value_counts().items():
        print(f"    {reason:<20} : {count:3d} trades")

    # Monthly P&L
    if len(entered) > 0:
        entered = entered.copy()
        entered["month"] = pd.to_datetime(entered["date"]).dt.to_period("M")
        monthly = entered.groupby("month")["opt_pnl_rs"].sum()
        print(f"\n  Monthly P&L:")
        for month, pnl in monthly.items():
            bar   = "▓" * int(abs(pnl) / 500) if pnl != 0 else ""
            color = "+" if pnl >= 0 else "-"
            print(f"    {month}   {color}₹{abs(pnl):6,.0f}  {bar}")

    # Trade log
    print(f"\n  Individual trades:")
    print(f"  {'Date':<12} {'Dir':<6} {'Entry':>7} {'Exit':>7} {'Move':>6} {'Opt P&L':>9} {'Reason':<14} {'T1?'}")
    print(f"  {'─'*12} {'─'*6} {'─'*7} {'─'*7} {'─'*6} {'─'*9} {'─'*14} {'─'*4}")
    for _, row in entered.iterrows():
        pnl_str = f"₹{row['opt_pnl_rs']:+,.0f}"
        print(
            f"  {str(row['date']):<12} {row['direction']:<6} "
            f"{row['entry_spot']:>7.0f} {row['exit_spot']:>7.0f} "
            f"{row['spot_move_pts']:>+6.0f} {pnl_str:>9} "
            f"{row['exit_reason']:<14} {'✓' if row['t1_hit'] else '✗'}"
        )

    # Save to CSV
    csv_path = f"logs/backtest_s1_{instrument.lower()}.csv"
    entered.to_csv(csv_path, index=False)
    print(f"\n  Full results saved to: {csv_path}")


# ── Main ──────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    target = sys.argv[1].upper() if len(sys.argv) > 1 else "NIFTY"

    if target == "BOTH":
        for inst in ["NIFTY", "BANKNIFTY"]:
            df = run_backtest(inst)
            print_report(df, inst)
    elif target in INSTRUMENTS:
        df = run_backtest(target)
        print_report(df, target)
    else:
        print(f"Unknown instrument: {target}. Use NIFTY, BANKNIFTY, or BOTH")
        sys.exit(1)
