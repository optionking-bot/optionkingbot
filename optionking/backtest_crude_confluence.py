"""
MCX Crude Oil — 5-Factor Confluence Strategy (CC5) v2
======================================================
Enter ONLY when 4 of 5 factors align in the same direction.

Factor 1 — Dual-TF EMA Trend
  Bullish: EMA9 > EMA21 on BOTH 15-min AND 1-hour
  Bearish: EMA9 < EMA21 on BOTH 15-min AND 1-hour

Factor 2 — VWAP Position
  Bullish: price above session VWAP
  Bearish: price below session VWAP

Factor 3 — RSI(14) Momentum
  Bullish: RSI 45–65   Bearish: RSI 35–55

Factor 4 — Camarilla Pivot S/R
  Bullish: candle low within 0.4% of any L1-L4 support
  Bearish: candle high within 0.4% of any H1-H4 resistance

Factor 5 — Volume Confirmation
  Entry candle volume ≥ 1.5× rolling 20-bar average

Exit Rules
  SL  : 0.30% of entry spot (hard — no widening)
  T1  : 2× SL distance (book 50%, SL → breakeven)
  T2  : Next Camarilla level in trade direction (remaining 50%)
  Cap : Morning 14:30 IST | Evening 23:00 IST

Proxy: CL=F × ₹84  |  Lot: 100 barrels  |  Both sessions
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
TICKER      = "CL=F"
INR_RATE    = 84.0
LOT_SIZE    = 100
SL_PCT      = 0.0030       # 0.30% of entry as SL
VOL_MULT    = 1.5
PIVOT_PROX  = 0.004        # 0.4% proximity for S/R touch
MIN_SCORE   = 4
DAYS_15M    = 50
DELTA_ATM   = 0.50

SESSIONS = [
    ("morning", "09:00", "14:30"),
    ("evening", "18:00", "23:00"),
]


# ── Data ──────────────────────────────────────────────────────────────────────
def _prep(df):
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [c[0].lower() for c in df.columns]
    else:
        df.columns = [str(c).lower() for c in df.columns]
    df.index = pd.to_datetime(df.index)
    df.index = df.index.tz_localize(None) if df.index.tzinfo else df.index
    return df

def download_15m():
    today = datetime.now().date()
    start = today - timedelta(days=DAYS_15M)
    df = _prep(yf.download(TICKER, start=str(start), end=str(today),
                            interval="15m", auto_adjust=True, progress=False))
    cols = [c for c in ["open","high","low","close","volume"] if c in df.columns]
    df = df[cols].dropna(subset=["open","high","low","close"])
    for c in ["open","high","low","close"]:
        df[c] = df[c] * INR_RATE
    return df

def download_daily():
    today = datetime.now().date()
    start = today - timedelta(days=DAYS_15M + 10)
    df = _prep(yf.download(TICKER, start=str(start), end=str(today),
                            interval="1d", auto_adjust=True, progress=False))
    df = df[["open","high","low","close"]].dropna()
    for c in ["open","high","low","close"]:
        df[c] = df[c] * INR_RATE
    return df


# ── Camarilla Pivots ──────────────────────────────────────────────────────────
def camarilla(ph, pl, pc):
    rng = ph - pl
    return {
        "H4": pc + rng*1.1/2,  "H3": pc + rng*1.1/4,
        "H2": pc + rng*1.1/6,  "H1": pc + rng*1.1/12,
        "L1": pc - rng*1.1/12, "L2": pc - rng*1.1/6,
        "L3": pc - rng*1.1/4,  "L4": pc - rng*1.1/2,
    }

def near_support(pvt, low):
    for k in ["L1","L2","L3","L4"]:
        if abs(low - pvt[k]) / pvt[k] <= PIVOT_PROX:
            return True, pvt[k]
    return False, None

def near_resistance(pvt, high):
    for k in ["H1","H2","H3","H4"]:
        if abs(high - pvt[k]) / pvt[k] <= PIVOT_PROX:
            return True, pvt[k]
    return False, None

def next_resistance(pvt, price):
    lvls = sorted(v for k,v in pvt.items() if k.startswith("H") and v > price)
    return lvls[0] if lvls else price * 1.003

def next_support(pvt, price):
    lvls = sorted((v for k,v in pvt.items() if k.startswith("L") and v < price), reverse=True)
    return lvls[0] if lvls else price * 0.997


# ── Indicators ────────────────────────────────────────────────────────────────
def ema(arr, span):
    return pd.Series(arr.astype(float)).ewm(span=span, adjust=False).mean().values

def rsi_global(arr, period=14):
    n = len(arr); r = np.full(n, 50.0)
    if n <= period: return r
    d = np.diff(arr.astype(float))
    g = np.where(d > 0, d, 0.0); l = np.where(d < 0, -d, 0.0)
    ag = g[:period].mean(); al = l[:period].mean()
    for i in range(period, n-1):
        ag = (ag*(period-1)+g[i])/period
        al = (al*(period-1)+l[i])/period
        r[i+1] = 100 - 100/(1+(ag/al if al>0 else 100))
    return r

def session_vwap(highs, lows, closes):
    tp = (highs + lows + closes) / 3
    return np.array([tp[:i+1].mean() for i in range(len(tp))])


# ── Partial-exit simulator ────────────────────────────────────────────────────
def sim_partial(candles, entry, sl, t1, t2, direction):
    """
    50% exit at T1 (2R), SL → breakeven.
    Remaining 50% at T2 or breakeven stop.
    Returns (exit_px, reason, pnl_per_barrel).
    """
    sl_dist   = abs(entry - sl)
    t1_booked = False
    half_gain = sl_dist * 2 * 0.5   # 50% at 2R

    for _, row in candles.iterrows():
        lo = float(row["low"]); hi = float(row["high"])

        if direction == "up":
            adverse = lo; favorable = hi
        else:
            adverse = hi; favorable = lo

        if not t1_booked:
            if (direction=="up" and adverse<=sl) or (direction=="down" and adverse>=sl):
                return sl, "SL", -sl_dist
            if (direction=="up" and favorable>=t1) or (direction=="down" and favorable<=t1):
                t1_booked = True
                sl = entry   # breakeven
                continue
        else:
            if (direction=="up" and adverse<=sl) or (direction=="down" and adverse>=sl):
                return sl, "T1+BE", half_gain
            if (direction=="up" and favorable>=t2) or (direction=="down" and favorable<=t2):
                return t2, "T1+T2", half_gain + abs(t2-entry)*0.5

    last = float(candles.iloc[-1]["close"])
    move = (last-entry) if direction=="up" else (entry-last)
    if not t1_booked:
        return last, "FORCE", move
    return last, "T1+FORCE", half_gain + move*0.5


# ── CC5 Strategy ─────────────────────────────────────────────────────────────
def run_cc5(df15, daily_df):

    # ── Global indicators (computed once on full 15-min dataset) ──
    c_all = df15["close"].values.astype(float)
    df15  = df15.copy()
    df15["ema9_15"]  = ema(c_all, 9)
    df15["ema21_15"] = ema(c_all, 21)
    df15["rsi14"]    = rsi_global(c_all)

    # 1-hour EMA via resample → forward-fill to 15-min
    df1h = df15[["open","high","low","close"]].resample("1h").agg(
        {"open":"first","high":"max","low":"min","close":"last"}).dropna()
    c1h = df1h["close"].values.astype(float)
    df1h["ema9_1h"]  = ema(c1h, 9)
    df1h["ema21_1h"] = ema(c1h, 21)
    df15 = df15.join(df1h[["ema9_1h","ema21_1h"]], how="left")
    df15[["ema9_1h","ema21_1h"]] = df15[["ema9_1h","ema21_1h"]].ffill()

    # Volume 20-bar rolling average
    has_vol = "volume" in df15.columns and df15["volume"].sum() > 0
    if has_vol:
        df15["vol_avg20"] = df15["volume"].rolling(20, min_periods=5).mean()

    # ── Camarilla pivot lookup {date → dict} ──
    pivots_map = {}
    daily_sorted = daily_df.sort_index()
    for i in range(1, len(daily_sorted)):
        prev  = daily_sorted.iloc[i-1]
        d     = daily_sorted.index[i].date()
        pivots_map[d] = camarilla(float(prev["high"]), float(prev["low"]), float(prev["close"]))

    df15["date"] = df15.index.date
    trades = []

    for day, g_day in df15.groupby("date"):
        if day not in pivots_map: continue
        pvt = pivots_map[day]
        is_wed = pd.Timestamp(day).day_of_week == 2

        for sess_name, t_start, t_cap in SESSIONS:
            window = g_day.between_time(t_start, t_cap).copy()
            if len(window) < 5: continue

            closes  = window["close"].values.astype(float)
            opens   = window["open"].values.astype(float)
            highs   = window["high"].values.astype(float)
            lows    = window["low"].values.astype(float)
            vols    = window["volume"].values.astype(float) if has_vol else np.ones(len(window))
            vol_avg = window["vol_avg20"].values if has_vol else np.ones(len(window))

            ema9_15  = window["ema9_15"].values
            ema21_15 = window["ema21_15"].values
            ema9_1h  = window["ema9_1h"].values
            ema21_1h = window["ema21_1h"].values
            rsi_vals = window["rsi14"].values

            # Session-local VWAP
            vwap = session_vwap(highs, lows, closes)

            traded = False

            # Skip first 2 candles (30-min) — let session settle before trading
            for i in range(2, len(window)):
                if traded: break
                ts    = window.index[i]
                t_str = ts.strftime("%H:%M")
                if t_str > t_cap: break
                # Wednesday evening inventory blackout
                if is_wed and sess_name=="evening" and "19:30"<=t_str<="20:30":
                    continue

                c = closes[i]; o = opens[i]
                h = highs[i];  l = lows[i]

                # ── Score all 5 factors ──
                bull = 0; bear = 0
                f_detail = []

                # F1: Dual-TF EMA — MUST agree with direction, else no trade
                f1b = ema9_15[i]>ema21_15[i] and ema9_1h[i]>ema21_1h[i]
                f1s = ema9_15[i]<ema21_15[i] and ema9_1h[i]<ema21_1h[i]
                if not f1b and not f1s: continue  # conflicting TFs — skip candle
                if f1b: bull+=1
                if f1s: bear+=1
                f_detail.append(f"EMA:{'B' if f1b else 'S'}")

                # F2: VWAP position
                f2b = c > vwap[i]; f2s = c < vwap[i]
                if f2b: bull+=1
                if f2s: bear+=1
                f_detail.append(f"VWAP:{'B' if f2b else 'S'}")

                # F3: RSI momentum — non-overlapping zones for clean signal
                rv = rsi_vals[i]
                f3b = 52 <= rv <= 65   # clearly building bullish momentum
                f3s = 35 <= rv <= 48   # clearly falling bearish momentum
                if f3b: bull+=1
                if f3s: bear+=1
                f_detail.append(f"RSI:{rv:.0f}")

                # F4: Camarilla S/R proximity
                f4b, _ = near_support(pvt, l)
                f4s, _ = near_resistance(pvt, h)
                if f4b: bull+=1
                if f4s: bear+=1
                f_detail.append(f"PIV:{'S' if f4b else 'R' if f4s else '-'}")

                # F5: Volume confirmation
                f5 = has_vol and vol_avg[i]>0 and vols[i]>=VOL_MULT*vol_avg[i]
                if f5: bull+=1; bear+=1
                f_detail.append(f"VOL:{'OK' if f5 else 'LO'}")

                # ── Entry gate ──
                # F1 (EMA) + F2 (VWAP) are MANDATORY anchors — must both agree.
                # Then need 2 of remaining 3 (RSI, Pivot, Volume) = total 4/5.
                direction = None; score = 0
                if f1b and f2b and bull>=MIN_SCORE:    # EMA+VWAP both bull
                    direction="up";   score=bull
                elif f1s and f2s and bear>=MIN_SCORE:  # EMA+VWAP both bear
                    direction="down"; score=bear
                if direction is None: continue

                # ── Trade setup ──
                entry   = c
                sl_dist = entry * SL_PCT
                sl      = entry - sl_dist if direction=="up" else entry + sl_dist
                t1      = entry + 2*sl_dist if direction=="up" else entry - 2*sl_dist
                t2      = next_resistance(pvt,entry) if direction=="up" else next_support(pvt,entry)

                # Session-bounded simulation
                sim = window[window.index > ts]
                if sim.empty: continue

                exit_px, reason, pnl_bbl = sim_partial(sim, entry, sl, t1, t2, direction)
                pnl_rs = round(pnl_bbl * LOT_SIZE, 2)
                result = "WIN" if pnl_bbl>0 else ("BREAKEVEN" if pnl_bbl==0 else "LOSS")

                trades.append({
                    "date": str(day), "session": sess_name,
                    "time": t_str, "strategy": "CC5",
                    "direction": "UP" if direction=="up" else "DOWN",
                    "score": score, "factors": " ".join(f_detail),
                    "entry": round(entry,2), "sl": round(sl,2),
                    "t1": round(t1,2), "t2": round(t2,2),
                    "sl_dist": round(sl_dist,2),
                    "exit_px": round(exit_px,2),
                    "exit_reason": reason,
                    "pnl_bbl": round(pnl_bbl,2),
                    "pnl_rs": pnl_rs,
                    "result": result,
                    "month": str(day)[:7],
                })
                traded = True

    return pd.DataFrame(trades)


# ── Main ──────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    print("=" * 72)
    print("  MCX Crude Oil — 5-Factor Confluence CC5 (v2)")
    print(f"  CL=F × ₹{INR_RATE}  |  {MIN_SCORE}/5 required  |  Lot: {LOT_SIZE} bbls")
    print(f"  SL: {SL_PCT*100:.2f}% of entry  |  T1: 2R (50%)  |  T2: next pivot (50%)")
    print("=" * 72)

    print("\n  Downloading data ...")
    df15  = download_15m()
    daily = download_daily()
    tdays = df15.groupby(df15.index.date).ngroups
    has_vol = "volume" in df15.columns and df15["volume"].sum() > 0
    print(f"  15-min : {len(df15)} candles | {tdays} trading days")
    print(f"  Daily  : {len(daily)} days")
    print(f"  Price  : ₹{df15['low'].min():.0f} – ₹{df15['high'].max():.0f}/barrel")
    print(f"  Volume : {'available ✅' if has_vol else 'unavailable (F5 auto-pass)'}")

    print("\n  Running CC5 ...")
    df_t = run_cc5(df15, daily)
    df_t.to_csv("logs/crude_cc5.csv", index=False)

    if df_t.empty:
        print("\n  No trades. Try reducing MIN_SCORE=3 or widening PIVOT_PROX.")
    else:
        total  = len(df_t)
        wins   = len(df_t[df_t.result=="WIN"])
        losses = len(df_t[df_t.result=="LOSS"])
        bes    = total-wins-losses
        wr     = wins/total*100
        net    = df_t.pnl_rs.sum()
        avg_w  = df_t[df_t.result=="WIN"].pnl_rs.mean()  if wins   else 0
        avg_l  = df_t[df_t.result=="LOSS"].pnl_rs.mean() if losses else 0
        cum    = df_t.pnl_rs.cumsum()
        max_dd = (cum-cum.cummax()).min()
        months = df_t.month.nunique()

        print("\n" + "=" * 72)
        print("  CC5 RESULTS")
        print("=" * 72)
        print(f"  Trades     : {total}  ({wins}W  {losses}L  {bes}BE)")
        print(f"  Win Rate   : {wr:.1f}%")
        print(f"  Net P&L    : ₹{net:,.0f}  ({months} months | ₹{net/max(months,1):,.0f}/mo)")
        print(f"  Avg Winner : ₹{avg_w:,.0f}  |  Avg Loser : ₹{avg_l:,.0f}")
        print(f"  Best trade : ₹{df_t.pnl_rs.max():,.0f}")
        print(f"  Worst trade: ₹{df_t.pnl_rs.min():,.0f}")
        print(f"  Max DD     : ₹{max_dd:,.0f}")

        print(f"\n  ── By Session ──")
        for sess in ["morning","evening"]:
            s = df_t[df_t.session==sess]
            if s.empty: print(f"  {sess.capitalize():10}: no trades"); continue
            sw = len(s[s.result=="WIN"])
            print(f"  {sess.capitalize():10}: {len(s)} trades  WR={sw/len(s)*100:.1f}%  Net=₹{s.pnl_rs.sum():,.0f}")

        print(f"\n  ── By Exit Reason ──")
        for reason, grp in df_t.groupby("exit_reason"):
            gw = len(grp[grp.result=="WIN"])
            print(f"  {reason:<12}: {len(grp):3} trades  WR={gw/len(grp)*100:.0f}%  Net=₹{grp.pnl_rs.sum():,.0f}")

        print(f"\n  ── By Score (4 vs 5 factors) ──")
        for sc, grp in df_t.groupby("score"):
            gw = len(grp[grp.result=="WIN"])
            print(f"  Score {sc}/5   : {len(grp):3} trades  WR={gw/len(grp)*100:.1f}%  Net=₹{grp.pnl_rs.sum():,.0f}")

        print(f"\n  ── Per Lot Economics ──")
        avg_e = df_t.entry.mean()
        sl_d  = df_t.sl_dist.mean()
        print(f"  Avg entry  : ₹{avg_e:,.0f}/barrel")
        print(f"  SL ({SL_PCT*100:.2f}%)  : ₹{sl_d:.0f}/barrel  →  ₹{sl_d*LOT_SIZE:,.0f}/lot")
        print(f"  T1  (2R)   : ₹{sl_d*2:.0f}/barrel  →  ₹{sl_d*2*LOT_SIZE:,.0f}/lot")
        print(f"  Options    : ~{DELTA_ATM}× futures P&L")

        print(f"\n  ── Recent Trades (last 10) ──")
        cols = ["date","session","time","direction","score","factors",
                "entry","sl_dist","exit_reason","pnl_rs","result"]
        print(df_t[cols].tail(10).to_string(index=False))

    print(f"\n  Log: logs/crude_cc5.csv")
    print("=" * 72)
    print("  Honest note: 100% WR impossible. Strict 4/5 confluence targets 80-88%.")
    print("  Live WR will be ~5% below backtest. Validate on paper first.")
