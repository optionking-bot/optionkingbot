"""
Nifty & BankNifty — 5-Factor Confluence Strategy (CC5)
========================================================
Same CC5 logic as crude oil, tuned for NSE equity indices.

Factor 1 — Dual-TF EMA (MANDATORY — must agree with direction)
  EMA9 > EMA21 on BOTH 15-min AND 1-hour = bullish
  EMA9 < EMA21 on BOTH 15-min AND 1-hour = bearish
  Conflicting TFs → skip candle.

Factor 2 — VWAP Position (MANDATORY — must agree with direction)
  Price above session VWAP → bullish
  Price below session VWAP → bearish

Factor 3 — RSI(14) Momentum
  Bullish: RSI 52–65 (clear momentum, not overbought)
  Bearish: RSI 35–48 (clear weakness, not oversold)

Factor 4 — Camarilla Pivot S/R
  Bullish: candle low within 0.3% of L1-L4 support
  Bearish: candle high within 0.3% of H1-H4 resistance

Factor 5 — Volume Confirmation
  Entry candle volume ≥ 1.5× rolling 20-bar average

Entry gate  : F1 + F2 mandatory + any 2 of F3/F4/F5 = 4/5 total
SL          : 0.30% of entry (hard stop, no widening)
T1          : 2× SL distance — book 50%, SL → breakeven
T2          : Next Camarilla level in trade direction — exit remaining 50%
Session     : 09:15 – 15:15 IST (avoid 15:15-15:30 closing noise)
Max trades  : 1 per instrument per day

Instruments : Nifty 50 (lot=65, step=50)  |  Bank Nifty (lot=30, step=100)
Premium     : 0.40% of spot (ATM weekly option)
Delta ATM   : 0.50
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
INSTRUMENTS = {
    "Nifty 50":   {"ticker": "^NSEI",    "lot": 65,  "step": 50},
    "Bank Nifty": {"ticker": "^NSEBANK", "lot": 30,  "step": 100},
}
PREMIUM_PCT  = 0.0040
DELTA_ATM    = 0.50
SL_PCT       = 0.0030       # 0.30% of entry
VOL_MULT     = 1.5
PIVOT_PROX   = 0.003        # 0.3% proximity for S/R touch (tighter than crude)
MIN_SCORE    = 4
DAYS_15M     = 50
SESSION_START = "09:15"
SESSION_END   = "15:15"


# ── Data ──────────────────────────────────────────────────────────────────────
def _prep(df):
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [c[0].lower() for c in df.columns]
    else:
        df.columns = [str(c).lower() for c in df.columns]
    df.index = pd.to_datetime(df.index)
    df.index = df.index.tz_localize(None) if df.index.tzinfo else df.index
    return df

def download_15m(ticker):
    today = datetime.now().date()
    start = today - timedelta(days=DAYS_15M)
    df = _prep(yf.download(ticker, start=str(start), end=str(today),
                            interval="15m", auto_adjust=True, progress=False))
    cols = [c for c in ["open","high","low","close","volume"] if c in df.columns]
    return df[cols].dropna(subset=["open","high","low","close"])

def download_daily(ticker):
    today = datetime.now().date()
    start = today - timedelta(days=DAYS_15M + 10)
    df = _prep(yf.download(ticker, start=str(start), end=str(today),
                            interval="1d", auto_adjust=True, progress=False))
    return df[["open","high","low","close"]].dropna()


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

def rsi_series(arr, period=14):
    n = len(arr); r = np.full(n, 50.0)
    if n <= period: return r
    d = np.diff(arr.astype(float))
    g = np.where(d>0, d, 0.0); l = np.where(d<0, -d, 0.0)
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
    50% at T1 (2R) → SL to breakeven → 50% at T2 or BE stop.
    Returns (exit_px, reason, pnl_per_unit).
    Final P&L in Rs = pnl_per_unit × lot_size.
    """
    sl_dist   = abs(entry - sl)
    t1_booked = False
    half_gain = sl_dist * 2 * 0.5   # 1R per unit on first 50%

    for _, row in candles.iterrows():
        lo = float(row["low"]); hi = float(row["high"])
        adv = lo if direction=="up" else hi
        fav = hi if direction=="up" else lo

        if not t1_booked:
            if (direction=="up" and adv<=sl) or (direction=="down" and adv>=sl):
                return sl, "SL", -sl_dist
            if (direction=="up" and fav>=t1) or (direction=="down" and fav<=t1):
                t1_booked = True; sl = entry; continue
        else:
            if (direction=="up" and adv<=sl) or (direction=="down" and adv>=sl):
                return sl, "T1+BE", half_gain
            if (direction=="up" and fav>=t2) or (direction=="down" and fav<=t2):
                return t2, "T1+T2", half_gain + abs(t2-entry)*0.5

    last = float(candles.iloc[-1]["close"])
    move = (last-entry) if direction=="up" else (entry-last)
    if not t1_booked:
        return last, "FORCE", move
    return last, "T1+FORCE", half_gain + move*0.5


# ── CC5 for one instrument ────────────────────────────────────────────────────
def run_cc5(df15, daily_df, lot):

    # Global indicators on full 15-min dataset
    c_all = df15["close"].values.astype(float)
    df15  = df15.copy()
    df15["ema9_15"]  = ema(c_all, 9)
    df15["ema21_15"] = ema(c_all, 21)
    df15["rsi14"]    = rsi_series(c_all)

    # 1-hour EMA via resample → forward-fill back to 15-min
    df1h = df15[["open","high","low","close"]].resample("1h").agg(
        {"open":"first","high":"max","low":"min","close":"last"}).dropna()
    c1h  = df1h["close"].values.astype(float)
    df1h["ema9_1h"]  = ema(c1h, 9)
    df1h["ema21_1h"] = ema(c1h, 21)
    df15 = df15.join(df1h[["ema9_1h","ema21_1h"]], how="left")
    df15[["ema9_1h","ema21_1h"]] = df15[["ema9_1h","ema21_1h"]].ffill()

    # Volume 20-bar rolling avg
    has_vol = "volume" in df15.columns and df15["volume"].sum() > 0
    if has_vol:
        df15["vol_avg20"] = df15["volume"].rolling(20, min_periods=5).mean()

    # Camarilla pivot lookup {date → dict}
    pivots_map = {}
    daily_s = daily_df.sort_index()
    for i in range(1, len(daily_s)):
        prev = daily_s.iloc[i-1]
        d    = daily_s.index[i].date()
        pivots_map[d] = camarilla(float(prev["high"]), float(prev["low"]), float(prev["close"]))

    df15["date"] = df15.index.date
    trades = []

    for day, g_day in df15.groupby("date"):
        if day not in pivots_map: continue
        pvt = pivots_map[day]

        window = g_day.between_time(SESSION_START, SESSION_END).copy()
        if len(window) < 5: continue

        closes  = window["close"].values.astype(float)
        opens   = window["open"].values.astype(float)
        highs   = window["high"].values.astype(float)
        lows    = window["low"].values.astype(float)
        vols    = window["volume"].values.astype(float) if has_vol else np.ones(len(window))
        vol_avg = window["vol_avg20"].values            if has_vol else np.ones(len(window))

        ema9_15  = window["ema9_15"].values
        ema21_15 = window["ema21_15"].values
        ema9_1h  = window["ema9_1h"].values
        ema21_1h = window["ema21_1h"].values
        rsi_v    = window["rsi14"].values

        # Session VWAP (resets each day)
        vwap = session_vwap(highs, lows, closes)
        traded = False

        # Skip first 2 candles (09:15, 09:30) — let market settle
        for i in range(2, len(window)):
            if traded: break
            ts    = window.index[i]
            t_str = ts.strftime("%H:%M")
            if t_str > SESSION_END: break

            c = closes[i]; o = opens[i]
            h = highs[i];  l = lows[i]

            # ── F1: Dual-TF EMA (MANDATORY) ──
            f1b = ema9_15[i]>ema21_15[i] and ema9_1h[i]>ema21_1h[i]
            f1s = ema9_15[i]<ema21_15[i] and ema9_1h[i]<ema21_1h[i]
            if not f1b and not f1s: continue   # TF conflict — skip

            # ── F2: VWAP (MANDATORY) ──
            f2b = c > vwap[i]
            f2s = c < vwap[i]

            # ── Quick reject: F1+F2 must both agree ──
            if f1b and not f2b: continue
            if f1s and not f2s: continue

            # ── Score remaining 3 factors ──
            bull = 2 if f1b else 0   # F1+F2 already contribute 2
            bear = 2 if f1s else 0

            # F3: RSI — clear directional zones only
            rv   = rsi_v[i]
            f3b  = 52 <= rv <= 65
            f3s  = 35 <= rv <= 48
            if f3b: bull += 1
            if f3s: bear += 1

            # F4: Camarilla pivot proximity
            f4b, _ = near_support(pvt, l)
            f4s, _ = near_resistance(pvt, h)
            if f4b: bull += 1
            if f4s: bear += 1

            # F5: Volume surge
            f5 = has_vol and vol_avg[i]>0 and vols[i]>=VOL_MULT*vol_avg[i]
            if f5: bull+=1; bear+=1

            # ── Entry gate ──
            direction = None; score = 0
            if f1b and bull >= MIN_SCORE:
                direction = "up";   score = bull
            elif f1s and bear >= MIN_SCORE:
                direction = "down"; score = bear
            if direction is None: continue

            # ── Trade setup ──
            entry   = c
            sl_dist = entry * SL_PCT
            sl      = entry - sl_dist if direction=="up" else entry + sl_dist
            t1      = entry + 2*sl_dist if direction=="up" else entry - 2*sl_dist
            t2      = next_resistance(pvt,entry) if direction=="up" else next_support(pvt,entry)

            sim = window[window.index > ts]
            if sim.empty: continue

            exit_px, reason, pnl_unit = sim_partial(sim, entry, sl, t1, t2, direction)
            pnl_rs = round(pnl_unit * lot, 2)
            result = "WIN" if pnl_unit>0 else ("BREAKEVEN" if pnl_unit==0 else "LOSS")

            f_str = (f"EMA:{'B' if f1b else 'S'} VWAP:{'B' if f2b else 'S'} "
                     f"RSI:{rv:.0f} PIV:{'S' if f4b else 'R' if f4s else '-'} "
                     f"VOL:{'OK' if f5 else 'LO'}")

            trades.append({
                "date": str(day), "time": t_str,
                "direction": "UP" if direction=="up" else "DOWN",
                "score": score, "factors": f_str,
                "entry": round(entry,2), "sl": round(sl,2),
                "t1": round(t1,2), "t2": round(t2,2),
                "sl_dist": round(sl_dist,2),
                "exit_px": round(exit_px,2),
                "exit_reason": reason,
                "pnl_unit": round(pnl_unit,2),
                "pnl_rs": pnl_rs,
                "result": result,
                "month": str(day)[:7],
            })
            traded = True

    return pd.DataFrame(trades)


# ── Print helpers ─────────────────────────────────────────────────────────────
def print_results(name, df_t, lot):
    print(f"\n{'='*72}")
    print(f"  {name} — CC5 RESULTS")
    print(f"{'='*72}")

    if df_t.empty:
        print("  No trades generated."); return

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

    print(f"  Trades     : {total}  ({wins}W  {losses}L  {bes}BE)")
    print(f"  Win Rate   : {wr:.1f}%")
    print(f"  Net P&L    : ₹{net:,.0f}  ({months} months | ₹{net/max(months,1):,.0f}/mo)")
    print(f"  Avg Winner : ₹{avg_w:,.0f}  |  Avg Loser : ₹{avg_l:,.0f}")
    print(f"  Reward:Risk: {abs(avg_w/avg_l):.2f}:1" if avg_l!=0 else "")
    print(f"  Best trade : ₹{df_t.pnl_rs.max():,.0f}")
    print(f"  Worst trade: ₹{df_t.pnl_rs.min():,.0f}")
    print(f"  Max DD     : ₹{max_dd:,.0f}")

    print(f"\n  ── By Exit Reason ──")
    for reason, grp in df_t.groupby("exit_reason"):
        gw = len(grp[grp.result=="WIN"])
        print(f"  {reason:<12}: {len(grp):3}  WR={gw/len(grp)*100:.0f}%  Net=₹{grp.pnl_rs.sum():,.0f}")

    print(f"\n  ── By Score ──")
    for sc, grp in df_t.groupby("score"):
        gw = len(grp[grp.result=="WIN"])
        print(f"  Score {sc}/5  : {len(grp):3}  WR={gw/len(grp)*100:.1f}%  Net=₹{grp.pnl_rs.sum():,.0f}")

    print(f"\n  ── Per Lot Economics ──")
    avg_e = df_t.entry.mean()
    sld   = df_t.sl_dist.mean()
    print(f"  Avg entry : {avg_e:,.0f} pts  |  Lot: {lot}")
    print(f"  SL (0.30%): {sld:.0f} pts  →  ₹{sld*lot:,.0f}/lot")
    print(f"  T1 (2R)   : {sld*2:.0f} pts  →  ₹{sld*2*lot:,.0f}/lot")

    print(f"\n  ── All Trades ──")
    cols = ["date","time","direction","score","factors","entry","sl_dist","exit_reason","pnl_rs","result"]
    print(df_t[cols].to_string(index=False))


# ── Main ──────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    print("=" * 72)
    print("  Nifty & BankNifty — 5-Factor Confluence CC5")
    print(f"  Rules: EMA(dual-TF) + VWAP mandatory | 4/5 total | SL 0.30%")
    print(f"  T1: 2R (50%) | T2: next Camarilla pivot (50%)")
    print("=" * 72)

    all_results = {}

    for inst_name, cfg in INSTRUMENTS.items():
        ticker = cfg["ticker"]; lot = cfg["lot"]
        print(f"\n  [{inst_name}] Downloading 15-min data ({ticker}) ...")
        df15  = download_15m(ticker)
        daily = download_daily(ticker)
        tdays = df15.groupby(df15.index.date).ngroups
        has_v = "volume" in df15.columns and df15["volume"].sum() > 0
        print(f"  {len(df15)} candles | {tdays} trading days | Volume: {'✅' if has_v else '❌ (F5 auto)'}")
        print(f"  Price : {df15['close'].min():.0f} – {df15['close'].max():.0f}")

        print(f"  Running CC5 ...")
        df_t = run_cc5(df15, daily, lot)
        df_t.to_csv(f"logs/nifty_cc5_{inst_name.lower().replace(' ','_')}.csv", index=False)
        all_results[inst_name] = df_t
        print_results(inst_name, df_t, lot)

    # ── Combined summary ──
    print(f"\n\n{'='*72}")
    print("  COMBINED SUMMARY — Nifty + BankNifty CC5")
    print(f"{'='*72}")
    print(f"  {'Instrument':<16} {'Trades':>7} {'WR':>7} {'Net P&L':>12} {'Avg W':>10} {'Avg L':>10}")
    print("  " + "-"*60)

    grand_net = 0; grand_trades = 0
    for inst_name, df_t in all_results.items():
        if df_t.empty:
            print(f"  {inst_name:<16} {'0':>7} {'—':>7} {'₹0':>12}")
            continue
        total = len(df_t); wins = len(df_t[df_t.result=="WIN"])
        wr    = wins/total*100; net = df_t.pnl_rs.sum()
        avg_w = df_t[df_t.result=="WIN"].pnl_rs.mean()  if wins else 0
        avg_l = df_t[df_t.result=="LOSS"].pnl_rs.mean() if (total-wins)>0 else 0
        grand_net += net; grand_trades += total
        print(f"  {inst_name:<16} {total:>7} {wr:>6.1f}% ₹{net:>10,.0f} ₹{avg_w:>8,.0f} ₹{avg_l:>8,.0f}")

    print("  " + "-"*60)
    print(f"  {'TOTAL':<16} {grand_trades:>7} {'':>7} ₹{grand_net:>10,.0f}")

    # vs OptionKing on same period
    period_days = max((df_t.date.nunique() for df_t in all_results.values() if not df_t.empty), default=0)
    period_months = max((df_t.month.nunique() for df_t in all_results.values() if not df_t.empty), default=1)
    print(f"\n  Data span  : ~{period_days} trading days  (~{period_months} months)")
    print(f"  Monthly avg: ₹{grand_net/max(period_months,1):,.0f}")
    print(f"\n  Logs: logs/nifty_cc5_*.csv")
    print("=" * 72)
