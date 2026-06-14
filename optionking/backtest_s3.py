"""
OptionKing — Strategy 3 First Hour Breakout Backtest
──────────────────────────────────────────────────────
Rules simulated exactly:
  • First hour range: 9:15-10:15 H/L on spot
  • Bias from last candle close of first hour:
      upper third → bullish | lower third → bearish | middle → skip
  • Consolidation after 10:15:
      5+ consecutive 5-min candles within 30% of first-hour range
      No consolidation by 11:30 → skip day
  • Entry on 5-min close breaking consolidation IN bias direction only
      (counter-bias breakouts skipped)
  • SL: opposite end of consolidation range on spot
  • Target: 1.5× consolidation width from entry, then trail swing lows/highs
  • Force exit: 2:45 PM

Run:  python3 backtest_s3.py
      python3 backtest_s3.py BANKNIFTY
      python3 backtest_s3.py BOTH
"""
import sys
import warnings
warnings.filterwarnings("ignore")

import yfinance as yf
import pandas as pd
import numpy as np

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

CONSOL_MIN_CANDLES  = 5        # min consecutive candles for consolidation
CONSOL_RANGE_PCT    = 0.30     # consolidation must be within 30% of first-hour range
CONSOL_DEADLINE     = (11, 30) # skip if no consolidation by this time
FORCE_EXIT          = (14, 45) # 2:45 PM
TARGET_MULT         = 1.5      # 1.5x consolidation width
SWING_LOOKBACK      = 3
PREMIUM_FACTOR      = 0.0040


# ── Data ──────────────────────────────────────────────────────────────────────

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


# ── Helpers ───────────────────────────────────────────────────────────────────

def get_bias(fh_close: float, fh_high: float, fh_low: float) -> str:
    rng       = fh_high - fh_low
    upper_thr = fh_low + rng * (2 / 3)
    lower_thr = fh_low + rng * (1 / 3)
    if fh_close >= upper_thr:
        return "bullish"
    elif fh_close <= lower_thr:
        return "bearish"
    return "middle"


def find_consolidation(post_fh: pd.DataFrame, fh_range: float) -> dict | None:
    """
    Scan post-first-hour candles for first consolidation zone.
    Returns {high, low, width, start_idx, end_idx} or None.
    """
    highs  = post_fh["high"].values
    lows   = post_fh["low"].values
    n      = len(post_fh)
    max_consol_range = fh_range * CONSOL_RANGE_PCT

    for start in range(n - CONSOL_MIN_CANDLES + 1):
        for end in range(start + CONSOL_MIN_CANDLES, min(start + 12, n + 1)):
            window_high = highs[start:end].max()
            window_low  = lows[start:end].min()
            if (window_high - window_low) <= max_consol_range:
                return {
                    "high":      float(window_high),
                    "low":       float(window_low),
                    "width":     float(window_high - window_low),
                    "start_idx": start,
                    "end_idx":   end - 1,
                }
    return None


def trail_swing(df: pd.DataFrame, from_idx: int, direction: str, lookback: int = 3) -> float:
    start = max(0, from_idx - lookback)
    if direction == "LONG":
        return float(df["low"].iloc[start:from_idx].min())
    return float(df["high"].iloc[start:from_idx].max())


# ── Day simulation ─────────────────────────────────────────────────────────────

def simulate_day(day_df: pd.DataFrame, vix_val, info: dict) -> dict | None:
    day      = day_df.index[0].normalize()
    fh_start = day.replace(hour=9,  minute=15, second=0, microsecond=0)
    fh_end   = day.replace(hour=10, minute=15, second=0, microsecond=0)
    deadline = day.replace(hour=CONSOL_DEADLINE[0], minute=CONSOL_DEADLINE[1], second=0, microsecond=0)
    force_t  = day.replace(hour=FORCE_EXIT[0],      minute=FORCE_EXIT[1],      second=0, microsecond=0)

    # ── First hour candles ────────────────────────────────────────────────
    fh_df = day_df[(day_df.index >= fh_start) & (day_df.index < fh_end)]
    if len(fh_df) < 5:
        return None

    fh_high  = float(fh_df["high"].max())
    fh_low   = float(fh_df["low"].min())
    fh_range = fh_high - fh_low
    fh_close = float(fh_df.iloc[-1]["close"])  # last candle of first hour

    bias = get_bias(fh_close, fh_high, fh_low)
    if bias == "middle":
        return {"date": day.date(), "skipped": True, "skip_reason": "middle bias",
                "fh_high": fh_high, "fh_low": fh_low, "bias": bias}

    # ── Post-first-hour candles ────────────────────────────────────────────
    post_fh = day_df[(day_df.index >= fh_end) & (day_df.index < force_t)].copy()
    if post_fh.empty:
        return None

    # Find consolidation (only look up to deadline)
    pre_deadline = post_fh[post_fh.index <= deadline]
    if len(pre_deadline) < CONSOL_MIN_CANDLES:
        return {"date": day.date(), "skipped": True, "skip_reason": "not enough candles before deadline",
                "fh_high": fh_high, "fh_low": fh_low, "bias": bias}

    consol = find_consolidation(pre_deadline, fh_range)
    if consol is None:
        return {"date": day.date(), "skipped": True, "skip_reason": "no consolidation by 11:30",
                "fh_high": fh_high, "fh_low": fh_low, "bias": bias}

    # ── Scan for breakout after consolidation forms ───────────────────────
    consol_end_time = pre_deadline.index[consol["end_idx"]]
    scan_df = post_fh[post_fh.index > consol_end_time]

    entry_i       = None
    entry_spot    = None
    entry_time    = None
    direction     = None

    for idx, row in scan_df.iterrows():
        if idx >= force_t:
            break
        c = float(row["close"])
        if bias == "bullish" and c > consol["high"]:
            direction  = "LONG"
            entry_spot = c
            entry_time = idx
            break
        elif bias == "bearish" and c < consol["low"]:
            direction  = "SHORT"
            entry_spot = c
            entry_time = idx
            break
        # Counter-bias breakout → skip day
        elif bias == "bullish" and c < consol["low"]:
            return {"date": day.date(), "skipped": True,
                    "skip_reason": "counter-bias breakdown (bearish break in bullish day)",
                    "fh_high": fh_high, "fh_low": fh_low, "bias": bias}
        elif bias == "bearish" and c > consol["high"]:
            return {"date": day.date(), "skipped": True,
                    "skip_reason": "counter-bias breakout (bullish break in bearish day)",
                    "fh_high": fh_high, "fh_low": fh_low, "bias": bias}

    if entry_time is None:
        return {"date": day.date(), "skipped": True, "skip_reason": "no breakout before 2:45",
                "fh_high": fh_high, "fh_low": fh_low, "bias": bias}

    # ── Exit simulation ───────────────────────────────────────────────────
    sl_spot     = consol["low"]  if direction == "LONG" else consol["high"]
    target_spot = entry_spot + TARGET_MULT * consol["width"] if direction == "LONG" \
                  else entry_spot - TARGET_MULT * consol["width"]
    premium     = round(entry_spot * PREMIUM_FACTOR, 2)

    post_entry = post_fh[post_fh.index > entry_time]
    t1_hit     = False
    swing_trail = None
    exit_spot   = entry_spot
    exit_time   = entry_time
    exit_reason = "FORCE_EXIT"

    post_list = list(post_entry.iterrows())
    for k, (idx, row) in enumerate(post_list):
        if idx >= force_t:
            exit_spot, exit_time, exit_reason = float(row["close"]), idx, "FORCE_EXIT"
            break

        c = float(row["close"])
        l = float(row["low"])
        h = float(row["high"])

        # SL: spot closes through opposite end of consolidation
        if direction == "LONG"  and c < sl_spot:
            exit_spot, exit_time, exit_reason = c, idx, "SL"
            break
        if direction == "SHORT" and c > sl_spot:
            exit_spot, exit_time, exit_reason = c, idx, "SL"
            break

        # T1: 1.5x consolidation width reached
        if not t1_hit:
            if direction == "LONG"  and c >= target_spot:
                t1_hit      = True
                swing_trail = l
                exit_reason = "T1_TRAIL"
            elif direction == "SHORT" and c <= target_spot:
                t1_hit      = True
                swing_trail = h
                exit_reason = "T1_TRAIL"
        else:
            # Trail behind 5-min swing low (long) / swing high (short)
            if direction == "LONG":
                swing_trail = max(swing_trail, l)
                if c < swing_trail:
                    exit_spot, exit_time, exit_reason = c, idx, "T2_TRAIL"
                    break
            else:
                swing_trail = min(swing_trail, h)
                if c > swing_trail:
                    exit_spot, exit_time, exit_reason = c, idx, "T2_TRAIL"
                    break
    else:
        if post_list:
            last_idx, last_row = post_list[-1]
            exit_spot   = float(last_row["close"])
            exit_time   = last_idx
            exit_reason = "FORCE_EXIT"

    # ── P&L ───────────────────────────────────────────────────────────────
    spot_move = (exit_spot - entry_spot) if direction == "LONG" else (entry_spot - exit_spot)

    # SL in premium terms: spot SL = opposite consolidation end → % of premium
    spot_sl_dist = abs(entry_spot - sl_spot)
    sl_pct_actual = spot_sl_dist / entry_spot * 100

    if exit_reason == "SL":
        opt_pnl_pts = -(premium * min(sl_pct_actual, 40) / 100)
        result      = "LOSS"
    elif exit_reason in ("T2_TRAIL", "T1_TRAIL"):
        t1_gain     = premium * (TARGET_MULT * 0.30)    # approximate T1 gain
        t2_pts      = max(0.0, spot_move * 0.50 * 0.50) # trail portion
        opt_pnl_pts = t1_gain + t2_pts
        result      = "WIN"
    else:
        opt_pnl_pts = spot_move * 0.50
        result      = "WIN" if spot_move > 0 else "LOSS"

    opt_pnl_rs   = round(opt_pnl_pts * info["lot_size"], 2)
    duration_min = int((exit_time - entry_time).total_seconds() / 60)

    return {
        "date":           day.date(),
        "skipped":        False,
        "bias":           bias,
        "fh_high":        round(fh_high, 1),
        "fh_low":         round(fh_low, 1),
        "fh_range":       round(fh_range, 1),
        "consol_high":    round(consol["high"], 1),
        "consol_low":     round(consol["low"], 1),
        "consol_width":   round(consol["width"], 1),
        "direction":      direction,
        "entry_time":     entry_time.strftime("%H:%M"),
        "exit_time":      exit_time.strftime("%H:%M"),
        "entry_spot":     round(entry_spot, 1),
        "exit_spot":      round(exit_spot, 1),
        "sl_spot":        round(sl_spot, 1),
        "target_spot":    round(target_spot, 1),
        "t1_hit":         t1_hit,
        "exit_reason":    exit_reason,
        "spot_move_pts":  round(spot_move, 1),
        "vix":            vix_val,
        "opt_premium":    premium,
        "opt_pnl_pts":    round(opt_pnl_pts, 2),
        "opt_pnl_rs":     opt_pnl_rs,
        "result":         result,
        "duration_min":   duration_min,
    }


# ── Runner ────────────────────────────────────────────────────────────────────

def run_backtest(instrument: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    info     = INSTRUMENTS[instrument]
    price_df = fetch_5min(info["yf_symbol"])
    vix_df   = fetch_daily_vix()

    if price_df.empty:
        return pd.DataFrame(), pd.DataFrame()

    trades_list  = []
    skipped_list = []

    for day in price_df.index.normalize().unique():
        day_df = price_df[price_df.index.normalize() == day].copy()
        if len(day_df) < 10:
            continue
        vix_val = None
        if not vix_df.empty:
            row = vix_df[vix_df.index.normalize() <= day]
            if not row.empty:
                vix_val = float(row["close"].iloc[-1])

        result = simulate_day(day_df, vix_val, info)
        if result is None:
            continue
        if result.get("skipped"):
            skipped_list.append(result)
        else:
            trades_list.append(result)

    return pd.DataFrame(trades_list), pd.DataFrame(skipped_list)


# ── Report ────────────────────────────────────────────────────────────────────

def print_report(trades: pd.DataFrame, skipped: pd.DataFrame, instrument: str):
    info = INSTRUMENTS[instrument]
    print(f"\n{'─'*64}")
    print(f"  RESULTS — Strategy 3 First Hour Breakout | {info['label']}")
    print(f"{'─'*64}")

    total_days = len(trades) + len(skipped)
    print(f"  Days in data        : {total_days}")

    if not skipped.empty:
        print(f"  Days skipped        : {len(skipped)}")
        for reason, cnt in skipped["skip_reason"].value_counts().items():
            print(f"    ↳ {reason:<42}: {cnt}")

    if trades.empty:
        print("  No trades generated.")
        return

    wins   = trades[trades["result"] == "WIN"]
    losses = trades[trades["result"] == "LOSS"]

    win_rate  = len(wins) / len(trades) * 100
    avg_win   = wins["opt_pnl_rs"].mean()   if len(wins)   > 0 else 0
    avg_loss  = losses["opt_pnl_rs"].mean() if len(losses) > 0 else 0
    rr        = abs(avg_win / avg_loss)     if avg_loss    != 0 else 0
    total_pnl = trades["opt_pnl_rs"].sum()

    pnl_curve = trades["opt_pnl_rs"].cumsum()
    max_dd    = (pnl_curve - pnl_curve.cummax()).min()

    max_loss_streak = cur = 0
    for r in trades["result"].tolist():
        cur = cur + 1 if r == "LOSS" else 0
        max_loss_streak = max(max_loss_streak, cur)

    print(f"  Trades taken        : {len(trades)}")
    print(f"    → LONG (CE buys)  : {len(trades[trades['direction']=='LONG'])}")
    print(f"    → SHORT (PE buys) : {len(trades[trades['direction']=='SHORT'])}")
    print(f"  Wins                : {len(wins)}")
    print(f"  Losses              : {len(losses)}")
    print(f"  Win rate            : {win_rate:.1f}%   (expected 45-50%)")
    print(f"  Avg win  (₹)        : ₹{avg_win:,.0f}")
    print(f"  Avg loss (₹)        : ₹{avg_loss:,.0f}")
    print(f"  R:R ratio           : {rr:.2f}")
    print(f"  Net P&L (₹)         : ₹{total_pnl:,.0f}")
    print(f"  Max drawdown        : ₹{max_dd:,.0f}")
    print(f"  Max loss streak     : {max_loss_streak}")
    print(f"  Lot size            : {info['lot_size']}")
    print(f"{'─'*64}")

    print(f"\n  Exit breakdown:")
    for reason, cnt in trades["exit_reason"].value_counts().items():
        pnl = trades[trades["exit_reason"] == reason]["opt_pnl_rs"].sum()
        print(f"    {reason:<24}: {cnt:3d} trades   ₹{pnl:+,.0f}")

    print(f"\n  Bias breakdown:")
    for bias in ["bullish", "bearish"]:
        sub = trades[trades["bias"] == bias]
        if sub.empty: continue
        wr  = len(sub[sub["result"]=="WIN"]) / len(sub) * 100
        pnl = sub["opt_pnl_rs"].sum()
        print(f"    {bias:<10}: {len(sub):3d} trades  WR={wr:.0f}%  P&L=₹{pnl:+,.0f}")

    t2 = trades.copy()
    t2["month"] = pd.to_datetime(t2["date"]).dt.to_period("M")
    monthly = t2.groupby("month")["opt_pnl_rs"].agg(["sum","count"])
    print(f"\n  Monthly P&L:")
    for month, row in monthly.iterrows():
        pnl = row["sum"]
        bar = "▓" * min(int(abs(pnl) / 300), 22)
        print(f"    {month}   {'+'if pnl>=0 else '-'}₹{abs(pnl):6,.0f}  ({int(row['count'])} trades)  {bar}")

    print(f"\n  Trade log:")
    print(f"  {'Date':<12} {'Bias':<8} {'Dir':<6} {'In':>5} {'Out':>5} "
          f"{'Entry':>7} {'Exit':>7} {'Move':>6} {'CW':>5} {'P&L':>9} {'Reason':<14} {'T1?'}")
    sep = f"  {'-'*12} {'-'*8} {'-'*6} {'-'*5} {'-'*5} {'-'*7} {'-'*7} {'-'*6} {'-'*5} {'-'*9} {'-'*14} {'-'*4}"
    print(sep)
    for _, row in trades.iterrows():
        pnl_str = f"₹{row['opt_pnl_rs']:+,.0f}"
        print(
            f"  {str(row['date']):<12} {row['bias']:<8} {row['direction']:<6} "
            f"{row['entry_time']:>5} {row['exit_time']:>5} "
            f"{row['entry_spot']:>7.0f} {row['exit_spot']:>7.0f} "
            f"{row['spot_move_pts']:>+6.0f} {row['consol_width']:>5.0f} "
            f"{pnl_str:>9} {row['exit_reason']:<14} {'✓' if row['t1_hit'] else '✗'}"
        )

    csv_path = f"logs/backtest_s3_{instrument.lower()}.csv"
    trades.to_csv(csv_path, index=False)
    print(f"\n  Saved to: {csv_path}")


# ── Entry ─────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    target  = sys.argv[1].upper() if len(sys.argv) > 1 else "NIFTY"
    targets = ["NIFTY", "BANKNIFTY"] if target == "BOTH" else [target]

    for inst in targets:
        print(f"\n{'='*64}")
        print(f"  Strategy 3 — First Hour Breakout | {INSTRUMENTS[inst]['label']}")
        print(f"  FH: 9:15-10:15 | Consol ≥{CONSOL_MIN_CANDLES} candles in ≤{CONSOL_RANGE_PCT*100:.0f}% of FH range")
        print(f"  Target: {TARGET_MULT}× consol width | Force exit: {FORCE_EXIT[0]}:{FORCE_EXIT[1]:02d}")
        print(f"{'='*64}")
        trades, skipped = run_backtest(inst)
        print_report(trades, skipped, inst)
