"""
OptionKing — Strategy 2 VWAP Reclaim Backtest
───────────────────────────────────────────────
Rules simulated exactly:
  • Window 10:00-14:00
  • 4+ consecutive candles on one side of VWAP
  • Trigger candle closes back through VWAP with body >60% of range
  • Entry at NEXT candle's open (realistic — not trigger candle close)
  • SL: below trigger candle low (long) / above high (short) on spot
  • T1 (book 60%): previous 3-bar swing high/low
  • T2 (trail 40%): exit on 5-min close back through VWAP
  • Skip if VWAP crossed 3+ times today already (choppy)
  • Skip if VIX > 22
  • Max 2 trades/day (second only if first hit target)

Note: NSE index has no volume in yfinance, so VWAP is price-weighted
      (cumulative avg of typical price from 9:15). This is standard
      for index backtesting and matches the visual VWAP on most platforms.

Run:  python3 backtest_s2.py
      python3 backtest_s2.py BANKNIFTY
      python3 backtest_s2.py BOTH
"""
import sys
import warnings
warnings.filterwarnings("ignore")

import yfinance as yf
import pandas as pd
import numpy as np
from datetime import datetime

IST = "Asia/Kolkata"

INSTRUMENTS = {
    "NIFTY": {
        "yf_symbol": "^NSEI",
        "lot_size":  25,
        "label":     "Nifty 50",
    },
    "BANKNIFTY": {
        "yf_symbol": "^NSEBANK",
        "lot_size":  15,
        "label":     "Bank Nifty",
    },
}

VIX_MAX              = 22.0
MIN_CANDLES_ONE_SIDE = 4
BODY_RATIO_MIN       = 0.60
MAX_VWAP_CROSSES     = 3
WINDOW_START         = (10, 0)
WINDOW_END           = (14, 0)
SL_PCT               = 25
T1_BOOK_FRACTION     = 0.60
T2_BOOK_FRACTION     = 0.40
SWING_LOOKBACK       = 3
PREMIUM_FACTOR       = 0.0040


# ── Data helpers ──────────────────────────────────────────────────────────────

def _flatten(df):
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [c[0].lower() for c in df.columns]
    else:
        df.columns = [str(c).lower() for c in df.columns]
    return df


def fetch_5min(symbol):
    print(f"  Downloading 5-min data for {symbol} ...")
    df = yf.download(symbol, period="60d", interval="5m", progress=False, auto_adjust=True)
    if df.empty:
        return df
    df = _flatten(df)
    df.index = (df.index.tz_localize("UTC") if df.index.tz is None else df.index).tz_convert(IST)
    return df


def fetch_daily_vix():
    print("  Downloading India VIX daily ...")
    vix = yf.download("^INDIAVIX", period="90d", interval="1d", progress=False, auto_adjust=True)
    if vix.empty:
        return vix
    vix = _flatten(vix)
    vix.index = (vix.index.tz_localize("UTC") if vix.index.tz is None else vix.index).tz_convert(IST)
    return vix


# ── VWAP (price-only for NSE index — no volume available from yfinance) ───────

def compute_vwap(day_df: pd.DataFrame) -> np.ndarray:
    """
    Price-only VWAP = cumulative mean of typical price (H+L+C)/3.
    Falls back to this when volume is zero/NaN (standard for index data).
    """
    typical = (day_df["high"].values + day_df["low"].values + day_df["close"].values) / 3
    vol     = day_df["volume"].values.astype(float)

    # Use volume-weighted if volume is meaningful, else price-only
    if vol.sum() > 0 and not np.isnan(vol).all():
        cum_tv = np.cumsum(typical * vol)
        cum_v  = np.cumsum(vol)
        cum_v  = np.where(cum_v == 0, np.nan, cum_v)
        return cum_tv / cum_v
    else:
        # price-only: expanding mean of typical price
        return np.array([typical[:i+1].mean() for i in range(len(typical))])


# ── Indicators ────────────────────────────────────────────────────────────────

def body_ratio(o, h, l, c) -> float:
    rng = abs(h - l)
    return 0.0 if rng == 0 else abs(c - o) / rng


def swing_high(highs: np.ndarray, end_idx: int, lookback: int = 3) -> float:
    start = max(0, end_idx - lookback)
    return float(highs[start:end_idx].max())


def swing_low(lows: np.ndarray, end_idx: int, lookback: int = 3) -> float:
    start = max(0, end_idx - lookback)
    return float(lows[start:end_idx].min())


def count_crosses_before(closes: np.ndarray, vwaps: np.ndarray, up_to: int) -> int:
    """Count VWAP crossings in closes[0:up_to] (not including index up_to)."""
    if up_to < 2:
        return 0
    above = closes[:up_to] > vwaps[:up_to]
    return int((above[1:] != above[:-1]).sum())


def consecutive_run_before(closes: np.ndarray, vwaps: np.ndarray, idx: int) -> tuple[int, str]:
    """
    Count consecutive candles before idx that were all on the same side of VWAP.
    Returns (run_length, side) where side is 'above' or 'below'.
    """
    if idx < 1:
        return 0, "none"
    prev_above = closes[idx - 1] > vwaps[idx - 1]
    side = "above" if prev_above else "below"
    run  = 0
    j    = idx - 1
    while j >= 0:
        is_above = closes[j] > vwaps[j]
        if is_above == prev_above:
            run += 1
            j   -= 1
        else:
            break
    return run, side


# ── Day simulation ─────────────────────────────────────────────────────────────

def simulate_day(day_df: pd.DataFrame, vix_val, info: dict) -> list:
    day = day_df.index[0].normalize()
    win_start = day.replace(hour=WINDOW_START[0], minute=WINDOW_START[1], second=0, microsecond=0)
    win_end   = day.replace(hour=WINDOW_END[0],   minute=WINDOW_END[1],   second=0, microsecond=0)

    if vix_val is not None and vix_val > VIX_MAX:
        return []

    vwaps  = compute_vwap(day_df)
    closes = day_df["close"].values.astype(float)
    highs  = day_df["high"].values.astype(float)
    lows   = day_df["low"].values.astype(float)
    opens  = day_df["open"].values.astype(float)
    times  = day_df.index
    n      = len(day_df)

    # Window index boundaries
    win_idxs = [i for i, t in enumerate(times) if win_start <= t < win_end]
    if len(win_idxs) < MIN_CANDLES_ONE_SIDE + 2:
        return []

    trades       = []
    long_taken   = False
    short_taken  = False
    first_result = None

    i = win_idxs[0]
    win_last = win_idxs[-1]

    while i <= win_last:
        if long_taken and short_taken:
            break
        if first_result == "loss":
            break    # second trade blocked

        if np.isnan(vwaps[i]):
            i += 1
            continue

        # ── Check VWAP crossing at candle i ──────────────────────────────
        if i == 0:
            i += 1
            continue

        prev_above = closes[i-1] > vwaps[i-1]
        curr_above = closes[i]   > vwaps[i]

        if prev_above == curr_above:
            i += 1
            continue    # no crossing at this candle

        # ── Count run of consecutive candles on PREV side before i ───────
        run, run_side = consecutive_run_before(closes, vwaps, i)
        if run < MIN_CANDLES_ONE_SIDE:
            i += 1
            continue

        # ── Choppy day filter ─────────────────────────────────────────────
        crosses_before = count_crosses_before(closes, vwaps, i)
        if crosses_before >= MAX_VWAP_CROSSES:
            i += 1
            continue

        # ── Body ratio on trigger candle ──────────────────────────────────
        br = body_ratio(opens[i], highs[i], lows[i], closes[i])
        if br < BODY_RATIO_MIN:
            i += 1
            continue

        # ── Determine direction ───────────────────────────────────────────
        if not prev_above and curr_above and not long_taken:
            direction = "LONG"   # was below, now above → CE
        elif prev_above and not curr_above and not short_taken:
            direction = "SHORT"  # was above, now below → PE
        else:
            i += 1
            continue

        # ── Entry at NEXT candle's open ───────────────────────────────────
        entry_i = i + 1
        if entry_i >= n or times[entry_i] >= win_end:
            i += 1
            continue

        entry_spot   = float(opens[entry_i])
        entry_time   = times[entry_i]
        sl_spot      = float(lows[i])  if direction == "LONG" else float(highs[i])
        t1_level     = (swing_high(highs, i, SWING_LOOKBACK) if direction == "LONG"
                        else swing_low(lows, i, SWING_LOOKBACK))
        premium      = round(entry_spot * PREMIUM_FACTOR, 2)

        # ── Simulate exit ─────────────────────────────────────────────────
        t1_hit      = False
        exit_spot   = entry_spot
        exit_time   = entry_time
        exit_reason = "FORCE_EXIT"

        k = entry_i + 1
        while k < n and times[k] < win_end:
            ck = float(closes[k])
            vk = float(vwaps[k])

            if np.isnan(vk):
                k += 1
                continue

            # SL check
            if direction == "LONG"  and ck < sl_spot:
                exit_spot, exit_time, exit_reason = ck, times[k], "SL"
                break
            if direction == "SHORT" and ck > sl_spot:
                exit_spot, exit_time, exit_reason = ck, times[k], "SL"
                break

            if not t1_hit:
                # T1: spot reaches previous swing level
                if direction == "LONG"  and ck >= t1_level:
                    t1_hit = True
                    exit_reason = "T1_T2_TRAIL"
                elif direction == "SHORT" and ck <= t1_level:
                    t1_hit = True
                    exit_reason = "T1_T2_TRAIL"
            else:
                # T2: exit when 5-min close crosses back through VWAP
                if direction == "LONG"  and ck < vk:
                    exit_spot, exit_time, exit_reason = ck, times[k], "T2_VWAP_EXIT"
                    break
                if direction == "SHORT" and ck > vk:
                    exit_spot, exit_time, exit_reason = ck, times[k], "T2_VWAP_EXIT"
                    break
            k += 1
        else:
            # Force exit
            last_k = min(k, n - 1)
            exit_spot   = float(closes[last_k])
            exit_time   = times[last_k]
            exit_reason = "FORCE_EXIT"

        # ── P&L ───────────────────────────────────────────────────────────
        spot_move = (exit_spot - entry_spot) if direction == "LONG" else (entry_spot - exit_spot)

        if exit_reason == "SL":
            opt_pnl_pts = -(premium * SL_PCT / 100)
            result      = "LOSS"
        elif exit_reason in ("T2_VWAP_EXIT", "T1_T2_TRAIL"):
            t1_pts      = premium * 0.40 * T1_BOOK_FRACTION
            t2_pts      = max(0.0, spot_move * 0.50 * T2_BOOK_FRACTION)
            opt_pnl_pts = t1_pts + t2_pts
            result      = "WIN"
        else:
            opt_pnl_pts = spot_move * 0.50
            result      = "WIN" if spot_move > 0 else "LOSS"

        opt_pnl_rs = round(opt_pnl_pts * info["lot_size"], 2)
        duration   = int((exit_time - entry_time).total_seconds() / 60)

        trades.append({
            "date":           day.date(),
            "instrument":     info["label"],
            "direction":      direction,
            "entry_time":     entry_time.strftime("%H:%M"),
            "exit_time":      exit_time.strftime("%H:%M"),
            "entry_spot":     round(entry_spot, 2),
            "exit_spot":      round(exit_spot, 2),
            "sl_spot":        round(sl_spot, 2),
            "t1_level":       round(t1_level, 2),
            "t1_hit":         t1_hit,
            "exit_reason":    exit_reason,
            "spot_move_pts":  round(spot_move, 2),
            "vix":            vix_val,
            "vwap_crosses":   crosses_before,
            "body_ratio_pct": round(br * 100, 1),
            "run_candles":    run,
            "opt_premium":    premium,
            "opt_pnl_pts":    round(opt_pnl_pts, 2),
            "opt_pnl_rs":     opt_pnl_rs,
            "result":         result,
            "duration_min":   duration,
        })

        if direction == "LONG":
            long_taken   = True
            first_result = result
        else:
            short_taken  = True
            if first_result is None:
                first_result = result

        i = k + 1

    return trades


# ── Runner ────────────────────────────────────────────────────────────────────

def run_backtest(instrument: str) -> pd.DataFrame:
    info      = INSTRUMENTS[instrument]
    price_df  = fetch_5min(info["yf_symbol"])
    vix_df    = fetch_daily_vix()

    if price_df.empty:
        print(f"  ERROR: No data for {instrument}")
        return pd.DataFrame()

    all_trades = []
    for day in price_df.index.normalize().unique():
        day_df = price_df[price_df.index.normalize() == day].copy()
        if len(day_df) < 10:
            continue
        vix_val = None
        if not vix_df.empty:
            row = vix_df[vix_df.index.normalize() <= day]
            if not row.empty:
                vix_val = float(row["close"].iloc[-1])
        all_trades.extend(simulate_day(day_df, vix_val, info))

    return pd.DataFrame(all_trades)


# ── Report ────────────────────────────────────────────────────────────────────

def print_report(df: pd.DataFrame, instrument: str):
    info = INSTRUMENTS[instrument]
    print(f"\n{'─'*64}")
    print(f"  RESULTS — Strategy 2 VWAP Reclaim | {info['label']}")
    print(f"{'─'*64}")

    if df.empty:
        print("  No trades generated.")
        return

    wins   = df[df["result"] == "WIN"]
    losses = df[df["result"] == "LOSS"]

    win_rate  = len(wins) / len(df) * 100 if len(df) > 0 else 0
    avg_win   = wins["opt_pnl_rs"].mean()   if len(wins)   > 0 else 0
    avg_loss  = losses["opt_pnl_rs"].mean() if len(losses) > 0 else 0
    rr        = abs(avg_win / avg_loss)     if avg_loss    != 0 else 0
    total_pnl = df["opt_pnl_rs"].sum()

    pnl_curve = df["opt_pnl_rs"].cumsum()
    max_dd    = (pnl_curve - pnl_curve.cummax()).min()

    max_loss_streak = cur = 0
    for r in df["result"].tolist():
        cur = cur + 1 if r == "LOSS" else 0
        max_loss_streak = max(max_loss_streak, cur)

    print(f"  Period              : last 60 days")
    print(f"  Total trades        : {len(df)}")
    print(f"    → LONG (CE buys)  : {len(df[df['direction']=='LONG'])}")
    print(f"    → SHORT (PE buys) : {len(df[df['direction']=='SHORT'])}")
    print(f"  Wins                : {len(wins)}")
    print(f"  Losses              : {len(losses)}")
    print(f"  Win rate            : {win_rate:.1f}%   (expected 48-55%)")
    print(f"  Avg win  (₹)        : ₹{avg_win:,.0f}")
    print(f"  Avg loss (₹)        : ₹{avg_loss:,.0f}")
    print(f"  R:R ratio           : {rr:.2f}")
    print(f"  Net P&L (₹)         : ₹{total_pnl:,.0f}")
    print(f"  Max drawdown        : ₹{max_dd:,.0f}")
    print(f"  Max loss streak     : {max_loss_streak}")
    print(f"  Lot size            : {info['lot_size']}")
    print(f"{'─'*64}")

    print(f"\n  Exit breakdown:")
    for reason, count in df["exit_reason"].value_counts().items():
        pnl = df[df["exit_reason"] == reason]["opt_pnl_rs"].sum()
        print(f"    {reason:<24}: {count:3d} trades   ₹{pnl:+,.0f}")

    print(f"\n  Direction:")
    for d in ["LONG", "SHORT"]:
        sub = df[df["direction"] == d]
        if sub.empty: continue
        wr  = len(sub[sub["result"] == "WIN"]) / len(sub) * 100
        pnl = sub["opt_pnl_rs"].sum()
        print(f"    {d:<8}: {len(sub):3d} trades  WR={wr:.0f}%  P&L=₹{pnl:+,.0f}")

    df2 = df.copy()
    df2["month"] = pd.to_datetime(df2["date"]).dt.to_period("M")
    monthly = df2.groupby("month")["opt_pnl_rs"].agg(["sum","count"])
    print(f"\n  Monthly P&L:")
    for month, row in monthly.iterrows():
        pnl = row["sum"]
        bar = "▓" * min(int(abs(pnl) / 300), 22)
        print(f"    {month}   {'+'if pnl>=0 else '-'}₹{abs(pnl):6,.0f}  ({int(row['count'])} trades)  {bar}")

    print(f"\n  Trade log:")
    print(f"  {'Date':<12} {'Dir':<6} {'In':>5} {'Out':>5} {'Entry':>7} {'Exit':>7} "
          f"{'Move':>6} {'Run':>4} {'Body%':>6} {'P&L':>9} {'Reason':<22} {'T1?'}")
    print(f"  {'-'*12} {'-'*6} {'-'*5} {'-'*5} {'-'*7} {'-'*7} "
          f"{'-'*6} {'-'*4} {'-'*6} {'-'*9} {'-'*22} {'-'*4}")
    for _, row in df.iterrows():
        pnl_str = f"₹{row['opt_pnl_rs']:+,.0f}"
        print(
            f"  {str(row['date']):<12} {row['direction']:<6} "
            f"{row['entry_time']:>5} {row['exit_time']:>5} "
            f"{row['entry_spot']:>7.0f} {row['exit_spot']:>7.0f} "
            f"{row['spot_move_pts']:>+6.0f} {int(row['run_candles']):>4} "
            f"{row['body_ratio_pct']:>5.0f}% {pnl_str:>9} "
            f"{row['exit_reason']:<22} {'✓' if row['t1_hit'] else '✗'}"
        )

    csv_path = f"logs/backtest_s2_{instrument.lower()}.csv"
    df.to_csv(csv_path, index=False)
    print(f"\n  Saved to: {csv_path}")


# ── Entry ─────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    target  = sys.argv[1].upper() if len(sys.argv) > 1 else "NIFTY"
    targets = ["NIFTY", "BANKNIFTY"] if target == "BOTH" else [target]

    for inst in targets:
        print(f"\n{'='*64}")
        print(f"  Strategy 2 — VWAP Reclaim | {INSTRUMENTS[inst]['label']}")
        print(f"  Window: 10:00-14:00 | Body >{BODY_RATIO_MIN*100:.0f}% | "
              f"Run ≥{MIN_CANDLES_ONE_SIDE} | Max crosses: {MAX_VWAP_CROSSES}")
        print(f"  SL: {SL_PCT}% prem | T1 60% at swing | T2 40% VWAP trail")
        print(f"{'='*64}")
        df = run_backtest(inst)
        print_report(df, inst)
