"""
USDINR Options Backtest — 4 Strategies
Data: 15-min candles via yfinance (~60 days available)

  AOB  Asian Open Breakout    : 9:00-9:30 range, breakout trade, cap 12:00
  LSB  London Session Breakout: 13:00-13:30 range, breakout trade, cap 16:00
  RFM  RBI Fix Fade           : Fade pre-fix drift >8 paise at 12:30, mean revert
  EMA  EMA Trend + ATR Filter : EMA9/21 cross on 15-min, ATR + RSI + VWAP filter

USDINR specifics:
  Lot size  : 1000 USD per lot
  Premium   : 0.30% of spot (ATM monthly option estimate)
  Delta ATM : 0.50
  Market hrs: 09:00 – 17:00 IST
  SL        : 30% of premium  |  T1 : 50% of premium
"""

import os
import pandas as pd
import numpy as np
import yfinance as yf
from datetime import datetime, timedelta
import warnings
warnings.filterwarnings("ignore")

os.makedirs("logs", exist_ok=True)

# ── Config ────────────────────────────────────────────────────────────────────
TICKER      = "INR=X"
LOT_SIZE    = 1000          # USD per lot
PREMIUM_PCT = 0.0030        # 0.30% of spot for ATM monthly option
DELTA_ATM   = 0.50
DAYS        = 50            # stay within yfinance 15-min cap (~60 days strict)

# ── Data download ─────────────────────────────────────────────────────────────
def download_15m():
    today = datetime.now().date()
    start = today - timedelta(days=DAYS)
    df = yf.download(TICKER, start=str(start), end=str(today),
                     interval="15m", auto_adjust=True, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [c[0].lower() for c in df.columns]
    else:
        df.columns = [str(c).lower() for c in df.columns]
    df.index = pd.to_datetime(df.index)
    df.index = df.index.tz_localize(None) if df.index.tzinfo else df.index
    return df[["open", "high", "low", "close"]].dropna()


# ── Shared helpers ─────────────────────────────────────────────────────────────
def sim_exit(candles, entry_spot, premium, direction, sl_pct, t1_pct):
    """
    Simulate option exit candle by candle.
    direction: 'up' (long CE) or 'down' (long PE)
    Returns: (exit_price, reason, pnl_pts_option)
    pnl_pts_option is in INR per unit — multiply by LOT_SIZE for Rs P&L.
    """
    sl_pts = -(premium * sl_pct / 100)
    t1_pts =  (premium * t1_pct / 100)
    for _, row in candles.iterrows():
        worst = (float(row["low"]) - entry_spot) if direction == "up" \
                else (entry_spot - float(row["high"]))
        best  = (float(row["high"]) - entry_spot) if direction == "up" \
                else (entry_spot - float(row["low"]))
        if worst * DELTA_ATM <= sl_pts:
            return float(row["low"] if direction == "up" else row["high"]), "SL", sl_pts
        if best * DELTA_ATM >= t1_pts:
            return float(row["high"] if direction == "up" else row["low"]), "T1_EXIT", t1_pts
    last  = candles.iloc[-1]
    smove = (float(last["close"]) - entry_spot) if direction == "up" \
            else (entry_spot - float(last["close"]))
    return float(last["close"]), "FORCE_EXIT", smove * DELTA_ATM


def make_record(day, strategy, direction, entry, exit_spot, premium,
                reason, pnl_pts):
    pnl_rs = round(pnl_pts * LOT_SIZE, 2)
    return {
        "date": str(day), "strategy": strategy,
        "direction": "UP" if direction == "up" else "DOWN",
        "entry_spot": round(entry, 4), "exit_spot": round(exit_spot, 4),
        "premium": round(premium, 4), "exit_reason": reason,
        "pnl_pts": round(pnl_pts, 4),
        "pnl_rs": pnl_rs,
        "result": "WIN" if pnl_pts > 0 else ("BREAKEVEN" if pnl_pts == 0 else "LOSS"),
        "month": str(day)[:7],
    }


def _atr(g, period=14):
    highs = g["high"].values.astype(float)
    lows  = g["low"].values.astype(float)
    closes = g["close"].values.astype(float)
    tr = np.maximum(highs - lows,
         np.maximum(np.abs(highs - np.roll(closes, 1)),
                    np.abs(lows  - np.roll(closes, 1))))
    tr[0] = highs[0] - lows[0]
    atr = np.zeros(len(tr))
    atr[:period] = tr[:period].mean()
    for i in range(period, len(tr)):
        atr[i] = (atr[i-1] * (period - 1) + tr[i]) / period
    return atr


def _rsi(closes, period=14):
    n = len(closes); rsi = np.full(n, 50.0)
    if n <= period: return rsi
    d = np.diff(closes)
    g = np.where(d > 0, d, 0.0); l = np.where(d < 0, -d, 0.0)
    ag = g[:period].mean(); al = l[:period].mean()
    for i in range(period, n - 1):
        ag = (ag * (period - 1) + g[i]) / period
        al = (al * (period - 1) + l[i]) / period
        rsi[i + 1] = 100.0 - 100.0 / (1.0 + (ag / al if al > 0 else 100.0))
    return rsi


# ── Strategy 1: AOB — Asian Open Breakout ─────────────────────────────────────
def run_aob(df):
    """
    Range = first 2 x 15-min candles (09:00 + 09:15) → 30-min window.
    Bias  = direction of 2nd candle close.
    Entry = open of breakout candle (close beyond range + 10% buffer).
    Cap   = 12:00. Range limits: 0.04–0.20 INR.
    """
    RANGE_MIN = 0.04    # 4 paise
    RANGE_MAX = 0.20    # 20 paise
    BUFFER    = 0.10    # 10% of range must be exceeded
    TIME_CAP  = "12:00"
    BODY_RATIO = 0.40

    trades = []; df["date"] = df.index.date
    for day, g in df.groupby("date"):
        g = g.between_time("09:00", "17:00")
        if len(g) < 4: continue
        fh = g.iloc[:2]
        rng_high = float(fh["high"].max())
        rng_low  = float(fh["low"].min())
        rng      = rng_high - rng_low
        if not (RANGE_MIN <= rng <= RANGE_MAX): continue

        # Bias from 2nd candle
        c2 = fh.iloc[1]
        bias = "up" if float(c2["close"]) >= float(c2["open"]) else "down"

        entry_spot = direction = entry_ts = None
        for ts, row in g.iloc[2:].iterrows():
            if ts.strftime("%H:%M") > TIME_CAP: break
            c = float(row["close"]); o = float(row["open"])
            h = float(row["high"]);  l = float(row["low"])
            body = abs(c - o); span = h - l
            ratio = body / span if span > 0 else 0
            if ratio < BODY_RATIO: continue
            if bias == "up"   and c > rng_high + rng * BUFFER:
                entry_spot, direction, entry_ts = float(row["open"]), "up",   ts; break
            if bias == "down" and c < rng_low  - rng * BUFFER:
                entry_spot, direction, entry_ts = float(row["open"]), "down", ts; break

        if entry_spot is None: continue
        premium = round(entry_spot * PREMIUM_PCT, 4)
        sim = g[g.index > entry_ts]
        if sim.empty: continue
        exit_px, reason, pnl = sim_exit(sim, entry_spot, premium, direction, 30, 50)
        trades.append(make_record(day, "AOB", direction, entry_spot, exit_px, premium, reason, pnl))
    return pd.DataFrame(trades)


# ── Strategy 2: LSB — London Session Breakout ─────────────────────────────────
def run_lsb(df):
    """
    Range = 13:00 + 13:15 candles (London pre-open window).
    Breakout from 13:30 onwards, cap 16:00.
    Range limits: 0.03–0.15 INR.
    """
    RANGE_MIN  = 0.03
    RANGE_MAX  = 0.15
    BUFFER     = 0.08
    START_TIME = "13:00"
    ENTRY_TIME = "13:30"
    TIME_CAP   = "16:00"
    BODY_RATIO = 0.40

    trades = []; df["date"] = df.index.date
    for day, g in df.groupby("date"):
        g = g.between_time("09:00", "17:00")
        lon_window = g.between_time(START_TIME, "13:29")
        if len(lon_window) < 2: continue
        rng_high = float(lon_window["high"].max())
        rng_low  = float(lon_window["low"].min())
        rng      = rng_high - rng_low
        if not (RANGE_MIN <= rng <= RANGE_MAX): continue

        # Bias: direction of last candle in window
        last_w = lon_window.iloc[-1]
        bias = "up" if float(last_w["close"]) >= float(last_w["open"]) else "down"

        entry_spot = direction = entry_ts = None
        entry_window = g.between_time(ENTRY_TIME, TIME_CAP)
        for ts, row in entry_window.iterrows():
            c = float(row["close"]); o = float(row["open"])
            h = float(row["high"]);  l = float(row["low"])
            body = abs(c - o); span = h - l
            ratio = body / span if span > 0 else 0
            if ratio < BODY_RATIO: continue
            if bias == "up"   and c > rng_high + rng * BUFFER:
                entry_spot, direction, entry_ts = float(row["open"]), "up",   ts; break
            if bias == "down" and c < rng_low  - rng * BUFFER:
                entry_spot, direction, entry_ts = float(row["open"]), "down", ts; break

        if entry_spot is None: continue
        premium = round(entry_spot * PREMIUM_PCT, 4)
        sim = g[g.index > entry_ts]
        if sim.empty: continue
        exit_px, reason, pnl = sim_exit(sim, entry_spot, premium, direction, 30, 50)
        trades.append(make_record(day, "LSB", direction, entry_spot, exit_px, premium, reason, pnl))
    return pd.DataFrame(trades)


# ── Strategy 3: RFM — RBI Fix Fade ────────────────────────────────────────────
def run_rfm(df):
    """
    RBI publishes reference rate ~12:30 IST daily.
    Measure drift from 10:00 to 12:30.
    If drift > MIN_DRIFT paise, fade the direction (mean reversion).
    Entry: open of 12:30 candle. SL: 30%, T1: 50%.
    """
    MIN_DRIFT  = 0.08   # 8 paise minimum move to trigger fade
    DRIFT_FROM = "10:00"
    FIX_TIME   = "12:30"
    TIME_CAP   = "15:30"

    trades = []; df["date"] = df.index.date
    for day, g in df.groupby("date"):
        g = g.between_time("09:00", "17:00")
        pre_fix = g.between_time(DRIFT_FROM, FIX_TIME)
        if len(pre_fix) < 3: continue

        drift_start = float(pre_fix.iloc[0]["open"])
        drift_end   = float(pre_fix.iloc[-1]["close"])
        drift       = drift_end - drift_start  # positive = USD strengthened

        if abs(drift) < MIN_DRIFT: continue

        # Fade: if USD rose sharply into fix, sell USD (expect reversal)
        direction = "down" if drift > 0 else "up"

        fix_candle = g.between_time(FIX_TIME, FIX_TIME)
        if fix_candle.empty:
            # Use first candle after fix time
            post = g[g.index > pre_fix.index[-1]]
            if post.empty: continue
            fix_candle = post.iloc[[0]]

        entry_ts   = fix_candle.index[0]
        entry_spot = float(fix_candle.iloc[0]["open"])
        premium    = round(entry_spot * PREMIUM_PCT, 4)

        sim = g[g.index > entry_ts]
        sim = sim.between_time(FIX_TIME, TIME_CAP)
        if sim.empty: continue
        exit_px, reason, pnl = sim_exit(sim, entry_spot, premium, direction, 30, 50)
        trades.append(make_record(day, "RFM", direction, entry_spot, exit_px, premium, reason, pnl))
    return pd.DataFrame(trades)


# ── Strategy 4: EMA Trend + ATR Filter ────────────────────────────────────────
def run_ema(df):
    """
    EMA9/21 crossover on 15-min candles.
    Filters: ATR(14) > 0.03 INR, RSI 35-65, VWAP dist < 0.20%, body ratio > 0.45.
    Max 2 trades/day. Force exit 16:30.
    """
    MAX_TRADES  = 2
    FORCE_EXIT  = "16:30"
    ATR_MIN     = 0.03      # 3 paise minimum ATR
    BODY_RATIO  = 0.40
    RSI_LO, RSI_HI = 35, 65
    VWAP_BAND   = 0.0025    # 0.25% of spot
    EMA_SEP_MIN = 0.00005   # 0.005% separation — relaxed for tight FX market

    df2 = df.copy()
    closes_all = df2["close"].values.astype(float)
    df2["ema9"]  = pd.Series(closes_all).ewm(span=9,  adjust=False).mean().values
    df2["ema21"] = pd.Series(closes_all).ewm(span=21, adjust=False).mean().values
    df2["date"]  = df2.index.date

    trades = []
    for day, g in df2.groupby("date"):
        g = g.between_time("09:00", "17:00").copy()
        if len(g) < 22: continue

        closes = g["close"].values.astype(float)
        opens  = g["open"].values.astype(float)
        highs  = g["high"].values.astype(float)
        lows   = g["low"].values.astype(float)
        ema9   = g["ema9"].values
        ema21  = g["ema21"].values
        tp     = (highs + lows + closes) / 3
        vwap   = np.array([tp[:i+1].mean() for i in range(len(tp))])
        atr    = _atr(g)
        rsi    = _rsi(closes)
        trades_today = 0

        for i in range(1, len(g)):
            if trades_today >= MAX_TRADES: break
            ts = g.index[i]
            if ts.strftime("%H:%M") > FORCE_EXIT: break

            prev_bull = ema9[i-1] > ema21[i-1]
            curr_bull = ema9[i]   > ema21[i]
            if prev_bull == curr_bull: continue

            body  = abs(closes[i] - opens[i])
            span  = highs[i] - lows[i]
            ratio = body / span if span > 0 else 0
            if ratio < BODY_RATIO: continue
            if atr[i] < ATR_MIN: continue
            vwap_dist = abs(closes[i] - vwap[i]) / vwap[i]
            if vwap_dist > VWAP_BAND: continue
            ema_sep = abs(ema9[i] - ema21[i]) / closes[i]
            if ema_sep < EMA_SEP_MIN: continue
            if not (RSI_LO <= rsi[i] <= RSI_HI): continue

            direction  = "up" if curr_bull else "down"
            entry_spot = closes[i]
            premium    = round(entry_spot * PREMIUM_PCT, 4)
            sim        = g[g.index > ts]
            if sim.empty: continue
            exit_px, reason, pnl = sim_exit(sim, entry_spot, premium, direction, 30, 50)
            trades.append(make_record(day, "EMA", direction, entry_spot, exit_px, premium, reason, pnl))
            trades_today += 1

    return pd.DataFrame(trades)


# ── Main ──────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    print("=" * 70)
    print("  USDINR Options Backtest — AOB | LSB | RFM | EMA")
    print(f"  Data: last ~{DAYS} calendar days | Lot: {LOT_SIZE} USD | Premium: {PREMIUM_PCT*100:.2f}%")
    print("=" * 70)

    print(f"\n  Downloading USDINR 15-min data ({TICKER}) ...")
    df = download_15m()
    trading_days = df.groupby(df.index.date).ngroups
    print(f"  {len(df)} candles | {trading_days} trading days")
    print(f"  Range: {df.index[0].date()} → {df.index[-1].date()}")
    print(f"  Spot range: {df['low'].min():.4f} – {df['high'].max():.4f} INR/USD\n")

    print("  Running strategies ...")
    r_aob = run_aob(df.copy())
    r_lsb = run_lsb(df.copy())
    r_rfm = run_rfm(df.copy())
    r_ema = run_ema(df.copy())

    # Save CSVs
    for label, res in [("aob", r_aob), ("lsb", r_lsb), ("rfm", r_rfm), ("ema", r_ema)]:
        res.to_csv(f"logs/usdinr_{label}.csv", index=False)

    # ── Per-strategy summary ──
    strats = [("AOB", "Asian Open Breakout",   r_aob),
              ("LSB", "London Session Breakout", r_lsb),
              ("RFM", "RBI Fix Fade",            r_rfm),
              ("EMA", "EMA Trend + ATR",         r_ema)]

    print("\n" + "=" * 70)
    print("  INDIVIDUAL STRATEGY RESULTS")
    print("=" * 70)
    for sid, sname, df_r in strats:
        if df_r.empty:
            print(f"\n  {sid} {sname}: No trades")
            continue
        total  = len(df_r)
        wins   = len(df_r[df_r.result == "WIN"])
        losses = len(df_r[df_r.result == "LOSS"])
        wr     = wins / total * 100 if total else 0
        net    = df_r.pnl_rs.sum()
        avg_w  = df_r[df_r.result == "WIN"].pnl_rs.mean()  if wins   else 0
        avg_l  = df_r[df_r.result == "LOSS"].pnl_rs.mean() if losses else 0
        best   = df_r.pnl_rs.max()
        worst  = df_r.pnl_rs.min()
        # Max drawdown (cumulative)
        cum    = df_r.pnl_rs.cumsum()
        roll_max = cum.cummax()
        dd     = (cum - roll_max).min()
        print(f"\n  ── {sid} | {sname} ──")
        print(f"     Trades : {total}  |  Win Rate : {wr:.1f}%  ({wins}W {losses}L)")
        print(f"     Net P&L: ₹{net:,.0f}  |  Avg W: ₹{avg_w:,.0f}  Avg L: ₹{avg_l:,.0f}")
        print(f"     Best   : ₹{best:,.0f}  |  Worst: ₹{worst:,.0f}  |  Max DD: ₹{dd:,.0f}")

    # ── Combined summary table ──
    print("\n\n" + "=" * 70)
    print("  USDINR BACKTEST — SUMMARY TABLE")
    print("=" * 70)
    print(f"  {'Strategy':<28} {'Trades':>7} {'WR':>7} {'Net P&L':>12} {'Avg W':>10} {'Avg L':>10}")
    print("  " + "-" * 66)
    total_pnl = 0; total_trades = 0
    for sid, sname, df_r in strats:
        if df_r.empty:
            label28 = (sid + " " + sname)[:28]
            print(f"  {label28:<28} {'0':>7}       {'0':>12}")
            continue
        total  = len(df_r)
        wins   = len(df_r[df_r.result == "WIN"])
        wr     = wins / total * 100 if total else 0
        net    = df_r.pnl_rs.sum()
        avg_w  = df_r[df_r.result == "WIN"].pnl_rs.mean()  if wins else 0
        avg_l  = df_r[df_r.result == "LOSS"].pnl_rs.mean() if (total - wins) > 0 else 0
        total_pnl += net; total_trades += total
        print(f"  {sid+' '+sname:<28} {total:>7} {wr:>6.1f}% ₹{net:>10,.0f} ₹{avg_w:>8,.0f} ₹{avg_l:>8,.0f}")
    print("  " + "-" * 66)
    print(f"  {'TOTAL':<28} {total_trades:>7} {'':>7} ₹{total_pnl:>10,.0f}")
    days_in_data = trading_days
    print(f"\n  Period  : ~{days_in_data} trading days  (~{days_in_data//22} months)")
    print(f"  Monthly : ₹{total_pnl / max(days_in_data/22, 1):,.0f} avg/month")
    print(f"  Per lot : ₹{total_pnl / total_trades:,.0f} avg per trade")
    print("\n  Trade logs saved to: logs/usdinr_*.csv")
    print("=" * 70)
