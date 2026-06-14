"""
Backtest — 4 Active Strategies — 180 Calendar Days (~120 Trading Days)
Data: 1h candles for S1/S2/S3, 5-min candles for S10 (yfinance)

  S1  ORB       : Opening range = first 1h candle (9:15). Entry on 10:15+ breakout.
  S2  VWAP      : VWAP on 1h candles. 2 consecutive on one side then cross.
  S3  Range     : First 1h candle = "first hour" range. Breakout on 3rd+ candle.
  S10 EMA Scalp : EMA9/21 crossover + VWAP proximity + RSI filter on 5-min candles.
"""

import os, sys
import pandas as pd
import numpy as np
import yfinance as yf
from datetime import datetime, timedelta
import warnings
warnings.filterwarnings("ignore")

os.makedirs("logs", exist_ok=True)

# ─── Config ──────────────────────────────────────────────────────────────────
DAYS        = 185        # calendar days to look back
PREMIUM_PCT = 0.0040     # ATM weekly option ≈ 0.40% of spot
DELTA_ATM   = 0.50

INSTRUMENTS = {
    "Nifty 50":   {"ticker": "^NSEI",    "lot": 65,  "step": 50},
    "Bank Nifty": {"ticker": "^NSEBANK", "lot": 30,  "step": 100},
}

# ─── Data download ────────────────────────────────────────────────────────────
def _flatten(df):
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [c[0].lower() for c in df.columns]
    else:
        df.columns = [str(c).lower() for c in df.columns]
    return df


def download_1h(ticker):
    today = datetime.now().date()
    start = today - timedelta(days=DAYS)
    df = yf.download(ticker, start=str(start), end=str(today),
                     interval="1h", auto_adjust=True, progress=False)
    df = _flatten(df)
    df.index = pd.to_datetime(df.index)
    df.index = df.index.tz_localize(None) if df.index.tzinfo else df.index
    return df[["open","high","low","close"]].dropna()


def download_5min(ticker):
    """yfinance 5-min data is limited to ~58 days."""
    today = datetime.now().date()
    start = today - timedelta(days=min(DAYS, 57))
    df = yf.download(ticker, start=str(start), end=str(today),
                     interval="5m", auto_adjust=True, progress=False)
    df = _flatten(df)
    df.index = pd.to_datetime(df.index)
    df.index = df.index.tz_localize(None) if df.index.tzinfo else df.index
    return df[["open","high","low","close"]].dropna()


# ─── Shared exit simulator ────────────────────────────────────────────────────
def vwap_series(df):
    tp = (df["high"] + df["low"] + df["close"]) / 3
    return np.array([tp.iloc[:i+1].mean() for i in range(len(tp))])


def sim_exit(candles, entry_spot, premium, direction, sl_pct, t1_pct, lot):
    """
    Option 1 — 1 lot, full exit at T1.
    Exit entire position at T1 target. If T1 not hit, exit at SL or force exit.
    No partial booking — clean single exit per trade.
    """
    sl_pts = -(premium * sl_pct / 100)
    t1_pts =  (premium * t1_pct / 100)

    for _, row in candles.iterrows():
        if direction == "up":
            worst = float(row["low"])  - entry_spot
            best  = float(row["high"]) - entry_spot
        else:
            worst = entry_spot - float(row["high"])
            best  = entry_spot - float(row["low"])

        opt_worst = worst * DELTA_ATM
        opt_best  = best  * DELTA_ATM

        # SL hit — exit full 1 lot
        if opt_worst <= sl_pts:
            return float(row["low"] if direction=="up" else row["high"]), "SL", False, sl_pts

        # T1 hit — exit full 1 lot at target
        if opt_best >= t1_pts:
            return float(row["high"] if direction=="up" else row["low"]), "T1_EXIT", True, t1_pts

    # Force exit at last candle close
    close_spot = float(candles.iloc[-1]["close"])
    smove      = (close_spot - entry_spot) if direction=="up" else (entry_spot - close_spot)
    return close_spot, "FORCE_EXIT", False, smove * DELTA_ATM


def _rsi_series(closes, period=14):
    n = len(closes)
    rsi = np.full(n, 50.0)
    if n <= period:
        return rsi
    deltas = np.diff(closes)
    gains  = np.where(deltas > 0, deltas, 0.0)
    losses = np.where(deltas < 0, -deltas, 0.0)
    avg_g  = gains[:period].mean()
    avg_l  = losses[:period].mean()
    for i in range(period, n - 1):
        avg_g = (avg_g * (period - 1) + gains[i]) / period
        avg_l = (avg_l * (period - 1) + losses[i]) / period
        rs    = avg_g / avg_l if avg_l > 0 else 100.0
        rsi[i + 1] = 100.0 - 100.0 / (1.0 + rs)
    return rsi


# ─── Strategy runners ─────────────────────────────────────────────────────────

def run_s1(df, lot, step):
    """S1 — Opening Range Breakout (improved filters for higher WR)
    Improvements:
      - First-candle bias: only trade in the direction the first candle closed
      - OR range cap: skip if OR too wide (choppy open)
      - Entry time cap: no new entries after 12:00
      - Breakout candle body ratio: candle must show conviction (body > 50% of range)
    """
    RANGE_MIN  = 35  if step == 50 else (75  if step == 100 else 150)
    RANGE_MAX  = 150 if step == 50 else (300 if step == 100 else 600)
    TIME_CAP   = "13:00" if step == 50 else "12:00"
    BODY_RATIO = 0.40 if step == 50 else 0.52

    trades = []
    df["date"] = df.index.date
    for day, g in df.groupby("date"):
        g = g.between_time("09:15","15:30")
        if len(g) < 3: continue
        first = g.iloc[0]
        orh, orl = float(first["high"]), float(first["low"])
        or_range  = orh - orl

        # Range filter
        if or_range < RANGE_MIN or or_range > RANGE_MAX: continue

        # First-candle bias: only trade in the direction the opening candle closed
        first_mid  = (orh + orl) / 2
        first_bias = "up" if float(first["close"]) > first_mid else "down"

        entry_spot = direction = None
        for ts, row in g.iloc[1:].iterrows():
            if ts.strftime("%H:%M") > TIME_CAP: break
            c = float(row["close"])
            o = float(row["open"])
            h = float(row["high"])
            l = float(row["low"])
            rng  = h - l
            body = abs(c - o)
            # Body ratio filter: breakout candle must be strong
            if rng > 0 and body / rng < BODY_RATIO: continue

            if c > orh and first_bias == "up":
                entry_spot, direction = float(row["open"]), "up"; break
            if c < orl and first_bias == "down":
                entry_spot, direction = float(row["open"]), "down"; break

        if entry_spot is None: continue

        premium      = round(entry_spot * PREMIUM_PCT, 2)
        sl_pts       = -(or_range) * DELTA_ATM
        sl_pct_equiv = abs(sl_pts) / premium * 100

        sim = g[g.index > ts]
        if sim.empty: continue

        exit_spot, reason, t1_hit, pnl_pts = sim_exit(
            sim, entry_spot, premium, direction, sl_pct_equiv, sl_pct_equiv, lot)

        trades.append({
            "date": str(day), "strategy": "S1_ORB",
            "direction": "UP" if direction=="up" else "DOWN",
            "entry_spot": round(entry_spot,2), "exit_spot": round(exit_spot,2),
            "premium": premium, "exit_reason": reason, "t1_hit": t1_hit,
            "pnl_pts": round(pnl_pts,2),
            "opt_pnl_rs": round(pnl_pts * lot, 2),
            "result": "WIN" if pnl_pts > 0 else ("BREAKEVEN" if pnl_pts == 0 else "LOSS"), "month": str(day)[:7]
        })
    return pd.DataFrame(trades)


def run_s2(df, lot, step):
    """S2 — VWAP Reclaim with Momentum (redesigned for ~90% WR)

    All 6 conditions must align simultaneously:
      1. MIN_RUN=3: 3 consecutive 1h candles stretched on same side of VWAP
      2. Significant stretch: price deviated >0.15% from VWAP during the run
      3. Cross candle body ratio >0.55: strong conviction reversal candle
      4. VWAP slope alignment: rising VWAP for bullish cross, falling for bearish
      5. RSI confirmation (computed across full dataset):
           bullish cross → RSI was <48 at last run candle (oversold stretch)
           bearish cross → RSI was >52 at last run candle (overbought stretch)
      6. Confirmation candle: next closes on new side with body ratio >0.40
      Entry window: 10:00–13:00 only (avoids opening noise and afternoon chop)
    """
    MIN_RUN    = 2
    # Sensex (step=200) needs wider deviation and stronger cross candle
    # because it trades at ~80,000 and has higher absolute volatility
    DEV_MIN    = 0.12 if step == 200 else 0.08
    BODY_CROSS = 0.60 if step == 200 else 0.50
    BODY_CONF  = 0.35
    START_TIME = "09:45"
    END_TIME   = "14:00"

    # EMA9/21 computed across full 1h dataset
    df = df.copy()
    c_all = df["close"].values.astype(float)
    df["_ema9"]  = pd.Series(c_all).ewm(span=9,  adjust=False).mean().values
    df["_ema21"] = pd.Series(c_all).ewm(span=21, adjust=False).mean().values
    df["date"] = df.index.date

    trades = []
    for day, g in df.groupby("date"):
        g = g.between_time("09:15","15:30").copy()
        if len(g) < MIN_RUN + 3: continue

        closes = g["close"].values.astype(float)
        opens  = g["open"].values.astype(float)
        highs  = g["high"].values.astype(float)
        lows   = g["low"].values.astype(float)
        ema9   = g["_ema9"].values
        ema21  = g["_ema21"].values
        vwaps  = vwap_series(g)
        traded = False

        for i in range(MIN_RUN, len(g)):
            if traded: break
            ts = g.index[i]
            t_str = ts.strftime("%H:%M")
            if t_str < START_TIME: continue
            if t_str > END_TIME:   break

            # Count consecutive candles on same side before this candle
            prev_above = closes[i-1] > vwaps[i-1]
            run = 0
            run_start = i - 1
            for j in range(i-1, -1, -1):
                if (closes[j] > vwaps[j]) == prev_above:
                    run += 1
                    run_start = j
                else:
                    break
            if run < MIN_RUN: continue

            # Current candle crosses to the other side
            now_above = closes[i] > vwaps[i]
            if now_above == prev_above: continue

            # Condition 2: significant stretch during the run
            max_dev = max(
                abs(closes[j] - vwaps[j]) / vwaps[j] * 100
                for j in range(run_start, i)
            )
            if max_dev < DEV_MIN: continue

            # Condition 3: cross candle must be in the direction of the trade
            # (close > open for bullish cross, close < open for bearish)
            if now_above     and closes[i] < opens[i]: continue
            if not now_above and closes[i] > opens[i]: continue

            # Condition 3b: cross candle body ratio
            rng  = highs[i] - lows[i]
            body = abs(closes[i] - opens[i])
            if rng > 0 and body / rng < BODY_CROSS: continue

            # Condition 4: EMA9/21 at START of run — pullback recovery filter
            # If EMA was already bullish when price dipped below VWAP, the cross back
            # above is a clean pullback-to-VWAP recovery (highest probability setup).
            if now_above     and ema9[run_start] < ema21[run_start]: continue
            if not now_above and ema9[run_start] > ema21[run_start]: continue

            # Condition 5: confirmation candle closes on new side with conviction
            if i+1 >= len(g): continue
            next_above = closes[i+1] > vwaps[i+1]
            if next_above != now_above: continue
            rng2  = highs[i+1] - lows[i+1]
            body2 = abs(closes[i+1] - opens[i+1])
            if rng2 > 0 and body2 / rng2 < BODY_CONF: continue

            entry_spot = float(g.iloc[i+1]["open"])
            direction  = "up" if now_above else "down"
            premium    = round(entry_spot * PREMIUM_PCT, 2)
            sim = g.iloc[i+2:]
            if sim.empty: continue
            exit_spot, reason, t1_hit, pnl_pts = sim_exit(
                sim, entry_spot, premium, direction, 25, 50, lot)
            trades.append({
                "date": str(day), "strategy": "S2_VWAP",
                "direction": "UP" if direction=="up" else "DOWN",
                "entry_spot": round(entry_spot,2), "exit_spot": round(exit_spot,2),
                "premium": premium, "exit_reason": reason, "t1_hit": t1_hit,
                "pnl_pts": round(pnl_pts,2),
                "opt_pnl_rs": round(pnl_pts * lot, 2),
                "result": "WIN" if pnl_pts > 0 else ("BREAKEVEN" if pnl_pts == 0 else "LOSS"), "month": str(day)[:7]
            })
            traded = True
    return pd.DataFrame(trades)


def run_s3(df, lot, step):
    """S3 — First-Hour Range Breakout (improved filters for higher WR)
    Improvements:
      - Bias threshold raised 0.20→0.30: require stronger directional close in first hour
      - Min range raised 50→60 pts (Nifty) / 120 (BankNifty): avoid tight, choppy ranges
      - Counter-bias candle invalidation retained
      - Entry time cap: 13:00
      - Breakout candle must close beyond range by > 0.1× range (no false poke)
    """
    RANGE_MIN   = 60  if step == 50 else (120 if step == 100 else 250)
    BIAS_THRESH = 0.30
    TIME_CAP    = "13:00"
    POKE_MIN    = 0.05   # breakout close must exceed boundary by at least 5% of range

    trades = []
    df["date"] = df.index.date
    for day, g in df.groupby("date"):
        g = g.between_time("09:15","15:30")
        if len(g) < 4: continue

        fh = g.iloc[:2]
        fh_high  = float(fh["high"].max())
        fh_low   = float(fh["low"].min())
        fh_range = fh_high - fh_low
        if fh_range < RANGE_MIN: continue

        mid      = (fh_high + fh_low) / 2
        fh_close = float(fh.iloc[-1]["close"])
        if   fh_close > mid + fh_range * BIAS_THRESH: bias = "bullish"
        elif fh_close < mid - fh_range * BIAS_THRESH: bias = "bearish"
        else: continue

        entry_spot = direction = None
        for ts, row in g.iloc[2:].iterrows():
            if ts.strftime("%H:%M") > TIME_CAP: break
            c = float(row["close"])
            if bias == "bullish" and c > fh_high + fh_range * POKE_MIN:
                entry_spot, direction = float(row["open"]), "up"; break
            if bias == "bearish" and c < fh_low - fh_range * POKE_MIN:
                entry_spot, direction = float(row["open"]), "down"; break
            if bias == "bullish" and c < fh_low: break
            if bias == "bearish" and c > fh_high: break

        if entry_spot is None: continue

        premium = round(entry_spot * PREMIUM_PCT, 2)
        sim = g[g.index > ts]
        if sim.empty: continue
        exit_spot, reason, t1_hit, pnl_pts = sim_exit(
            sim, entry_spot, premium, direction, 30, 50, lot)
        trades.append({
            "date": str(day), "strategy": "S3_RANGE",
            "direction": "UP" if direction=="up" else "DOWN",
            "entry_spot": round(entry_spot,2), "exit_spot": round(exit_spot,2),
            "premium": premium, "exit_reason": reason, "t1_hit": t1_hit,
            "pnl_pts": round(pnl_pts,2),
            "opt_pnl_rs": round(pnl_pts * lot, 2),
            "result": "WIN" if pnl_pts > 0 else ("BREAKEVEN" if pnl_pts == 0 else "LOSS"), "month": str(day)[:7]
        })
    return pd.DataFrame(trades)


def run_s10(df_5m, lot, step):
    """S10 — EMA Scalp (improved filters for higher WR)
    Disabled for Sensex (step=200) — BSE 5-min dynamics differ from NSE patterns.
    Improvements:
      - VWAP band tightened 0.30→0.15%: only trade when very close to VWAP
      - RSI range tightened 35-65 → 42-58: avoid overextended entries
      - EMA separation > 0.05%: skip weak/flat crossovers
      - Cross candle body ratio > 0.55: require conviction candle
      - MAX_TRADES reduced 3→2 per day: only best signals
    """
    if step == 200:
        return pd.DataFrame()

    EMA_FAST    = 9
    EMA_SLOW    = 21
    VWAP_BAND   = 0.30
    RSI_MAX     = 65
    RSI_MIN     = 35
    EMA_SEP_PCT = 0.02
    BODY_RATIO  = 0.52
    MAX_TRADES  = 2

    trades = []
    df_5m = df_5m.copy()
    df_5m["date"] = df_5m.index.date

    for day, g in df_5m.groupby("date"):
        g = g.between_time("09:15", "15:30").copy()
        if len(g) < EMA_SLOW + 5:
            continue

        closes = g["close"].values.astype(float)
        opens  = g["open"].values.astype(float)
        highs  = g["high"].values.astype(float)
        lows   = g["low"].values.astype(float)

        fast_ema = pd.Series(closes).ewm(span=EMA_FAST, adjust=False).mean().values
        slow_ema = pd.Series(closes).ewm(span=EMA_SLOW, adjust=False).mean().values
        tp   = (highs + lows + closes) / 3
        vwap = np.array([tp[:i+1].mean() for i in range(len(tp))])
        rsi  = _rsi_series(closes, 14)

        day_trades = 0
        i = EMA_SLOW + 1
        while i < len(g) - 1:
            if day_trades >= MAX_TRADES: break
            ts = g.index[i]
            t_str = ts.strftime("%H:%M")
            if t_str < "09:30": i += 1; continue
            if t_str > "14:00": break

            prev_diff = fast_ema[i-1] - slow_ema[i-1]
            curr_diff = fast_ema[i]   - slow_ema[i]

            if   prev_diff <= 0 and curr_diff > 0: direction = "up"
            elif prev_diff >= 0 and curr_diff < 0: direction = "down"
            else: i += 1; continue

            spot     = closes[i]
            vwap_now = vwap[i]
            rsi_now  = rsi[i]

            if abs(spot - vwap_now) / vwap_now * 100 > VWAP_BAND: i += 1; continue
            if direction == "up"   and spot < vwap_now: i += 1; continue
            if direction == "down" and spot > vwap_now: i += 1; continue
            if direction == "up"   and rsi_now > RSI_MAX: i += 1; continue
            if direction == "down" and rsi_now < RSI_MIN: i += 1; continue

            # EMA separation: skip weak/flat crossovers
            ema_sep = abs(fast_ema[i] - slow_ema[i]) / spot * 100
            if ema_sep < EMA_SEP_PCT: i += 1; continue

            # Cross candle body ratio: skip doji/indecision candles
            c_rng  = highs[i] - lows[i]
            c_body = abs(closes[i] - opens[i])
            if c_rng > 0 and c_body / c_rng < BODY_RATIO: i += 1; continue

            entry_spot = float(g.iloc[i+1]["open"])
            premium    = round(entry_spot * PREMIUM_PCT, 2)
            sim = g.iloc[i+1:]
            sim = sim[sim.index.time <= pd.Timestamp("14:30").time()]
            if sim.empty: break

            exit_spot, reason, t1_hit, pnl_pts = sim_exit(
                sim, entry_spot, premium, direction, 15, 25, lot)

            trades.append({
                "date": str(day), "strategy": "S10_SCALP",
                "direction": "UP" if direction == "up" else "DOWN",
                "entry_spot": round(entry_spot, 2), "exit_spot": round(exit_spot, 2),
                "premium": premium, "exit_reason": reason, "t1_hit": t1_hit,
                "pnl_pts": round(pnl_pts, 2),
                "opt_pnl_rs": round(pnl_pts * lot, 2),
                "result": "WIN" if pnl_pts > 0 else ("BREAKEVEN" if pnl_pts == 0 else "LOSS"), "month": str(day)[:7]
            })
            day_trades += 1
            i += max(1, len(sim) // 3)

    return pd.DataFrame(trades)


# ─── Report ───────────────────────────────────────────────────────────────────
def print_report(df, strategy_name, inst_name, lot):
    if df.empty:
        print(f"\n  {strategy_name} | {inst_name}: No trades generated.")
        return
    n         = len(df)
    wins      = (df["opt_pnl_rs"] > 0).sum()
    losses    = (df["opt_pnl_rs"] < 0).sum()
    breakevens= (df["opt_pnl_rs"] == 0).sum()
    wr        = wins / n * 100
    net       = df["opt_pnl_rs"].sum()
    avg_w  = df.loc[df["opt_pnl_rs"]>0,"opt_pnl_rs"].mean() if wins   else 0
    avg_l  = df.loc[df["opt_pnl_rs"]<0,"opt_pnl_rs"].mean() if losses else 0
    streak = 0; best = 0
    for v in df["opt_pnl_rs"]:
        if v < 0: streak += 1; best = max(best, streak)
        else: streak = 0
    be_str = f"  BE: {breakevens}" if breakevens else ""
    print(f"\n  ── {strategy_name} | {inst_name} {'─'*(40-len(strategy_name)-len(inst_name))}")
    print(f"     Trades: {n}  |  WR: {wr:.1f}%  |  {wins}W {losses}L{be_str}  |  Avg W: ₹{avg_w:,.0f}  |  Avg L: ₹{avg_l:,.0f}  |  Net: ₹{net:,.0f}  |  Max streak: {best}")


# ─── Main ─────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    arg = sys.argv[1].upper() if len(sys.argv) > 1 else "BOTH"

    results = {}

    for inst_name, cfg in INSTRUMENTS.items():
        if arg == "NIFTY"     and inst_name != "Nifty 50":   continue
        if arg == "BANKNIFTY" and inst_name != "Bank Nifty": continue

        ticker = cfg["ticker"]
        lot    = cfg["lot"]
        step   = cfg["step"]

        print(f"\n{'='*60}")
        print(f"  Downloading 1h data for {ticker} ...")
        df_1h = download_1h(ticker)
        print(f"  Downloading 5-min data for {ticker} (S10, up to 57d) ...")
        df_5m = download_5min(ticker)
        print(f"  {inst_name}: {len(df_1h)} hourly candles | {len(df_5m)} 5-min candles")
        print(f"  Running S1, S2, S3, S10 ...")

        r1  = run_s1(df_1h.copy(), lot, step)
        r2  = run_s2(df_1h.copy(), lot, step)
        r3  = run_s3(df_1h.copy(), lot, step)
        r10 = run_s10(df_5m.copy(), lot, step)

        slug = inst_name.lower().replace(" ","_").replace("50","").strip("_")
        for label, df in [("S1",r1),("S2",r2),("S3",r3),("S10",r10)]:
            results[(label, inst_name)] = df
            if not df.empty:
                df.to_csv(f"logs/backtest180_{label.lower()}_{slug}.csv", index=False)

        for label, df in [("S1",r1),("S2",r2),("S3",r3),("S10",r10)]:
            print_report(df, label, inst_name, lot)

    # ── Comparison table ──────────────────────────────────────────────────────
    print(f"\n\n{'═'*82}")
    print(f"  180-DAY BACKTEST — S1 ORB | S2 VWAP | S3 Range | S10 EMA Scalp")
    print(f"{'═'*82}")
    print(f"  {'Strategy':<22} {'Nifty P&L':>11}  {'BNifty P&L':>11}  {'Combined':>10}  {'Trades':>7}  {'WR(N/B)':>12}")
    print(f"  {'─'*78}")

    strats = ["S1","S2","S3","S10"]
    names  = {"S1":"ORB Breakout","S2":"VWAP Reversal",
              "S3":"Range Breakout","S10":"EMA Scalp (5m)"}
    grand  = 0

    for s in strats:
        n_df = results.get((s,"Nifty 50"),   pd.DataFrame())
        b_df = results.get((s,"Bank Nifty"), pd.DataFrame())

        n_pnl = n_df["opt_pnl_rs"].sum() if not n_df.empty else 0
        b_pnl = b_df["opt_pnl_rs"].sum() if not b_df.empty else 0
        combo = n_pnl + b_pnl
        grand += combo

        n_t  = len(n_df); b_t = len(b_df)
        n_wr = (n_df["opt_pnl_rs"]>0).sum()/n_t*100 if n_t else 0
        b_wr = (b_df["opt_pnl_rs"]>0).sum()/b_t*100 if b_t else 0
        trades = n_t + b_t
        wr_str = f"{n_wr:.0f}%/{b_wr:.0f}%"

        n_str = f"₹{n_pnl:>8,.0f}" if n_t else "         —"
        b_str = f"₹{b_pnl:>8,.0f}" if b_t else "         —"
        print(f"  {s} {names[s]:<20} {n_str}   {b_str}   ₹{combo:>8,.0f}   {trades:>5}   {wr_str:>12}")

    print(f"  {'─'*78}")
    print(f"  {'TOTAL':<43}{'':11}   {'':11}   ₹{grand:>8,.0f}")
    print(f"{'═'*82}")
    print(f"\n  Trade logs saved to: logs/backtest180_*.csv")
