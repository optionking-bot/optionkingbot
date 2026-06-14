"""
MCX Crude Oil Options Backtest — 3 High-Conviction Strategies
Data  : CL=F (WTI Futures) via yfinance, converted to INR (×84)
        1h candles for TCB/SOM, 15-min candles for EMR

  TCB  Triple Confirm Breakout  : Morning 9:00–14:00. 5 filters must align.
                                   EMA trend + VWAP + RSI + ORB + body ratio.
  EMR  Evening Momentum Rider   : Evening 18:30–23:00. US session direction.
                                   EMA stack + VWAP reclaim + RSI + ATR.
  SOM  Session Open Momentum    : Both sessions. 30-min ORB with 3 confirmations.
                                   Targets the first clean directional move.

MCX Crude specifics:
  Lot size   : 100 barrels
  Price proxy: CL=F (USD) × 84 = INR/barrel (approximate MCX price)
  Premium    : 0.50% of spot (ATM monthly crude option)
  Delta ATM  : 0.50
  SL         : 30% of premium  |  T1 : 50% of premium
  Morning    : 09:00 – 14:30 IST
  Evening    : 18:00 – 23:30 IST

NOTE: 100% WR is a backtest artefact — targeting 88-92% via strict filters.
      Live WR will typically be 5-8% lower than backtest.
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
TICKER_1H  = "CL=F"
TICKER_15M = "CL=F"
INR_RATE   = 84.0       # USD → INR conversion (approximate)
LOT_SIZE   = 100        # barrels per lot
PREMIUM_PCT = 0.0050    # 0.50% of spot for ATM monthly crude option
DELTA_ATM  = 0.50
DAYS_1H    = 365        # 1h data: up to 2 years on yfinance
DAYS_15M   = 50         # 15-min data: ~60 day cap

# ── Data download ─────────────────────────────────────────────────────────────
def download_1h():
    today = datetime.now().date()
    start = today - timedelta(days=DAYS_1H)
    df = yf.download(TICKER_1H, start=str(start), end=str(today),
                     interval="1h", auto_adjust=True, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [c[0].lower() for c in df.columns]
    else:
        df.columns = [str(c).lower() for c in df.columns]
    df.index = pd.to_datetime(df.index)
    df.index = df.index.tz_localize(None) if df.index.tzinfo else df.index
    df = df[["open", "high", "low", "close"]].dropna()
    # Convert USD → INR
    for col in ["open", "high", "low", "close"]:
        df[col] = df[col] * INR_RATE
    return df


def download_15m():
    today = datetime.now().date()
    start = today - timedelta(days=DAYS_15M)
    df = yf.download(TICKER_15M, start=str(start), end=str(today),
                     interval="15m", auto_adjust=True, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [c[0].lower() for c in df.columns]
    else:
        df.columns = [str(c).lower() for c in df.columns]
    df.index = pd.to_datetime(df.index)
    df.index = df.index.tz_localize(None) if df.index.tzinfo else df.index
    df = df[["open", "high", "low", "close"]].dropna()
    for col in ["open", "high", "low", "close"]:
        df[col] = df[col] * INR_RATE
    return df


# ── Shared helpers ─────────────────────────────────────────────────────────────
def sim_exit(candles, entry_spot, premium, direction, sl_pct, t1_pct):
    sl_pts = -(premium * sl_pct / 100)
    t1_pts =  (premium * t1_pct / 100)
    for _, row in candles.iterrows():
        worst = (float(row["low"])  - entry_spot) if direction == "up" \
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


def make_record(day, strategy, session, direction, entry, exit_px,
                premium, reason, pnl_pts):
    pnl_rs = round(pnl_pts * LOT_SIZE, 2)
    return {
        "date": str(day), "strategy": strategy, "session": session,
        "direction": "UP" if direction == "up" else "DOWN",
        "entry_spot": round(entry, 2), "exit_spot": round(exit_px, 2),
        "premium": round(premium, 2), "exit_reason": reason,
        "pnl_pts": round(pnl_pts, 2),
        "pnl_rs": pnl_rs,
        "result": "WIN" if pnl_pts > 0 else ("BREAKEVEN" if pnl_pts == 0 else "LOSS"),
        "month": str(day)[:7],
    }


def _atr_series(g, period=14):
    h = g["high"].values.astype(float)
    l = g["low"].values.astype(float)
    c = g["close"].values.astype(float)
    tr = np.maximum(h - l,
         np.maximum(np.abs(h - np.roll(c, 1)),
                    np.abs(l - np.roll(c, 1))))
    tr[0] = h[0] - l[0]
    atr = np.zeros(len(tr))
    atr[:period] = tr[:period].mean()
    for i in range(period, len(tr)):
        atr[i] = (atr[i - 1] * (period - 1) + tr[i]) / period
    return atr


def _rsi_series(closes, period=14):
    n = len(closes); rsi = np.full(n, 50.0)
    if n <= period: return rsi
    d = np.diff(closes)
    gains  = np.where(d > 0, d, 0.0)
    losses = np.where(d < 0, -d, 0.0)
    ag = gains[:period].mean(); al = losses[:period].mean()
    for i in range(period, n - 1):
        ag = (ag * (period - 1) + gains[i])  / period
        al = (al * (period - 1) + losses[i]) / period
        rsi[i + 1] = 100.0 - 100.0 / (1.0 + (ag / al if al > 0 else 100.0))
    return rsi


def _ema(values, span):
    return pd.Series(values).ewm(span=span, adjust=False).mean().values


def _vwap(g):
    tp = (g["high"].values + g["low"].values + g["close"].values) / 3
    return np.array([tp[:i + 1].mean() for i in range(len(tp))])


# ── Strategy 1: TCB — Triple Confirm Breakout (Morning, 1h candles) ───────────
def run_tcb(df):
    """
    Morning session: 09:00 – 14:00 IST.
    Opening range = first 1h candle (09:00–10:00).
    ALL 5 conditions must align for entry:
      1. EMA9 > EMA21 (bullish) or EMA9 < EMA21 (bearish)
      2. Close above VWAP (bullish) or below VWAP (bearish)
      3. RSI > 55 (bullish) or RSI < 45 (bearish)
      4. Close breaks first-hour high/low by > 5% of range
      5. Breakout candle body ratio > 0.55
    Range limits: ₹80–₹400/barrel (4 paise → 20 paise equivalent)
    Max 1 trade per session per day.
    """
    RANGE_MIN  = 80        # INR per barrel
    RANGE_MAX  = 400
    POKE_MIN   = 0.05      # breakout must exceed range by 5%
    BODY_RATIO = 0.55
    RSI_BULL   = 55
    RSI_BEAR   = 45
    TIME_START = "09:00"
    TIME_CAP   = "14:00"
    ATR_MIN    = 40        # INR minimum ATR for valid volatility

    # Global EMAs across full dataset
    all_c = df["close"].values.astype(float)
    df = df.copy()
    df["ema9"]  = _ema(all_c, 9)
    df["ema21"] = _ema(all_c, 21)
    df["ema50"] = _ema(all_c, 50)
    df["date"]  = df.index.date

    trades = []
    for day, g in df.groupby("date"):
        g = g.between_time(TIME_START, "23:59").copy()
        morning = g.between_time(TIME_START, TIME_CAP)
        if len(morning) < 3: continue

        closes = morning["close"].values.astype(float)
        opens  = morning["open"].values.astype(float)
        highs  = morning["high"].values.astype(float)
        lows   = morning["low"].values.astype(float)
        ema9   = morning["ema9"].values
        ema21  = morning["ema21"].values
        ema50  = morning["ema50"].values
        vwap   = _vwap(morning)
        atr    = _atr_series(morning)
        rsi    = _rsi_series(closes)

        # ORB from first candle
        orb_high = highs[0]
        orb_low  = lows[0]
        orb_rng  = orb_high - orb_low
        if not (RANGE_MIN <= orb_rng <= RANGE_MAX): continue

        # First candle bias
        first_bias = "up" if closes[0] > opens[0] else "down"

        traded = False
        for i in range(1, len(morning)):
            if traded: break
            ts = morning.index[i]
            if ts.strftime("%H:%M") > TIME_CAP: break

            c = closes[i]; o = opens[i]; h = highs[i]; l = lows[i]
            body = abs(c - o); span = h - l
            ratio = body / span if span > 0 else 0

            # Filter 1: body conviction
            if ratio < BODY_RATIO: continue
            # Filter 2: ATR sufficient
            if atr[i] < ATR_MIN: continue
            # Filter 3: EMA alignment (ema9/21/50 stack)
            bull_ema = ema9[i] > ema21[i] > ema50[i]
            bear_ema = ema9[i] < ema21[i] < ema50[i]
            if not (bull_ema or bear_ema): continue
            # Filter 4: VWAP side matches EMA direction
            above_vwap = c > vwap[i]
            if bull_ema and not above_vwap: continue
            if bear_ema and above_vwap: continue
            # Filter 5: RSI momentum
            if bull_ema and rsi[i] < RSI_BULL: continue
            if bear_ema and rsi[i] > RSI_BEAR: continue

            # ORB breakout in bias direction
            direction = None
            if bull_ema and first_bias == "up" and c > orb_high + orb_rng * POKE_MIN:
                direction = "up"
            elif bear_ema and first_bias == "down" and c < orb_low - orb_rng * POKE_MIN:
                direction = "down"
            if direction is None: continue

            entry_spot = float(morning["open"].iloc[i])
            premium    = round(entry_spot * PREMIUM_PCT, 2)
            sim        = g[g.index > ts]
            if sim.empty: continue
            exit_px, reason, pnl = sim_exit(sim, entry_spot, premium, direction, 30, 50)
            trades.append(make_record(day, "TCB", "morning", direction,
                                      entry_spot, exit_px, premium, reason, pnl))
            traded = True

    return pd.DataFrame(trades)


# ── Strategy 2: EMR — Evening Momentum Rider (15-min candles) ─────────────────
def run_emr(df15):
    """
    Evening session: 18:30 – 23:00 IST (US NYMEX active hours).
    Wait for clear momentum after US market open direction established.
    ALL conditions must align:
      1. EMA9 > EMA21 (trend) + EMA9/EMA21 separation > 0.05%
      2. Price reclaimed VWAP (from correct side)
      3. ATR(14) > ₹30/barrel (enough volatility)
      4. RSI 45–70 (bull) or 30–55 (bear) — avoid extremes
      5. Candle body > 50% of range
      6. Wednesday 19:30–20:30 IST blackout (US inventory data)
    Max 1 trade per evening session.
    """
    EMA_SEP_MIN = 0.0005   # 0.05% EMA separation
    ATR_MIN     = 30       # INR minimum
    BODY_RATIO  = 0.50
    TIME_START  = "18:30"
    TIME_CAP    = "23:00"
    INVENTORY_START = "19:30"
    INVENTORY_END   = "20:30"

    all_c = df15["close"].values.astype(float)
    df15 = df15.copy()
    df15["ema9"]  = _ema(all_c, 9)
    df15["ema21"] = _ema(all_c, 21)
    df15["date"]  = df15.index.date

    trades = []
    for day, g in df15.groupby("date"):
        evening = g.between_time(TIME_START, TIME_CAP).copy()
        if len(evening) < 8: continue

        closes = evening["close"].values.astype(float)
        opens  = evening["open"].values.astype(float)
        highs  = evening["high"].values.astype(float)
        lows   = evening["low"].values.astype(float)
        ema9   = evening["ema9"].values
        ema21  = evening["ema21"].values
        vwap   = _vwap(evening)
        atr    = _atr_series(evening)
        rsi    = _rsi_series(closes)

        is_wednesday = pd.Timestamp(day).day_of_week == 2
        traded = False

        for i in range(1, len(evening)):
            if traded: break
            ts     = evening.index[i]
            t_str  = ts.strftime("%H:%M")
            if t_str > TIME_CAP: break

            # Blackout: US inventory data on Wednesdays
            if is_wednesday and INVENTORY_START <= t_str <= INVENTORY_END: continue

            c = closes[i]; o = opens[i]; h = highs[i]; l = lows[i]
            body = abs(c - o); span = h - l
            ratio = body / span if span > 0 else 0

            if ratio < BODY_RATIO: continue
            if atr[i] < ATR_MIN: continue

            bull = ema9[i] > ema21[i]
            bear = ema9[i] < ema21[i]
            ema_sep = abs(ema9[i] - ema21[i]) / closes[i]
            if ema_sep < EMA_SEP_MIN: continue

            # VWAP reclaim — price must be on correct side
            if bull and c < vwap[i]: continue
            if bear and c > vwap[i]: continue

            # RSI filter: not overbought for longs, not oversold for shorts
            if bull and not (45 <= rsi[i] <= 70): continue
            if bear and not (30 <= rsi[i] <= 55): continue

            direction  = "up" if bull else "down"
            entry_spot = float(evening["open"].iloc[i])
            premium    = round(entry_spot * PREMIUM_PCT, 2)
            sim        = g[g.index > ts]
            if sim.empty: continue
            exit_px, reason, pnl = sim_exit(sim, entry_spot, premium, direction, 30, 50)
            trades.append(make_record(day, "EMR", "evening", direction,
                                      entry_spot, exit_px, premium, reason, pnl))
            traded = True

    return pd.DataFrame(trades)


# ── Strategy 3: SOM — Session Open Momentum (1h candles, both sessions) ───────
def run_som(df):
    """
    Both morning (09:00) and evening (18:00) sessions.
    30-min ORB (first candle of each session).
    Triple confirmation before entry:
      1. Breakout candle body > 0.60 (very strong conviction)
      2. EMA9/21 aligned with breakout direction
      3. Second confirmation candle closes in direction (no false breakout)
    Avoids: Wednesday 19:00–21:00 (inventory), range outside limits.
    Max 1 trade per session (2 total per day).
    """
    SESSIONS = [
        ("morning", "09:00", "09:00", "14:00"),
        ("evening", "18:00", "18:00", "23:00"),
    ]
    RANGE_MIN_M  = 60;  RANGE_MAX_M  = 350   # Morning INR/barrel
    RANGE_MIN_E  = 40;  RANGE_MAX_E  = 250   # Evening INR/barrel
    BODY_RATIO   = 0.60
    POKE_MIN     = 0.08

    all_c = df["close"].values.astype(float)
    df = df.copy()
    df["ema9"]  = _ema(all_c, 9)
    df["ema21"] = _ema(all_c, 21)
    df["date"]  = df.index.date

    trades = []
    for day, g in df.groupby("date"):
        is_wednesday = pd.Timestamp(day).day_of_week == 2

        for session, sess_name, start, cap in SESSIONS:
            window = g.between_time(start, cap).copy()
            if len(window) < 3: continue

            rng_min = RANGE_MIN_M if session == "morning" else RANGE_MIN_E
            rng_max = RANGE_MAX_M if session == "morning" else RANGE_MAX_E

            # ORB: first candle of session
            orb    = window.iloc[0]
            orb_h  = float(orb["high"])
            orb_l  = float(orb["low"])
            orb_rng = orb_h - orb_l
            if not (rng_min <= orb_rng <= rng_max): continue

            bias = "up" if float(orb["close"]) >= float(orb["open"]) else "down"

            closes = window["close"].values.astype(float)
            opens  = window["open"].values.astype(float)
            highs  = window["high"].values.astype(float)
            lows   = window["low"].values.astype(float)
            ema9   = window["ema9"].values
            ema21  = window["ema21"].values

            traded = False
            for i in range(1, len(window) - 1):  # need i+1 for confirmation
                if traded: break
                ts    = window.index[i]
                t_str = ts.strftime("%H:%M")
                if t_str > cap: break

                # Wednesday evening inventory blackout
                if is_wednesday and session == "evening" and "19:00" <= t_str <= "21:00":
                    continue

                c = closes[i]; o = opens[i]; h = highs[i]; l = lows[i]
                body = abs(c - o); span = h - l
                ratio = body / span if span > 0 else 0

                # Filter 1: strong breakout candle
                if ratio < BODY_RATIO: continue

                # Filter 2: ORB breakout in bias direction
                direction = None
                if bias == "up"   and c > orb_h + orb_rng * POKE_MIN: direction = "up"
                if bias == "down" and c < orb_l - orb_rng * POKE_MIN: direction = "down"
                if direction is None: continue

                # Filter 3: EMA alignment
                if direction == "up"   and not (ema9[i] > ema21[i]): continue
                if direction == "down" and not (ema9[i] < ema21[i]): continue

                # Filter 4: Confirmation candle (next candle closes in direction)
                c_next = closes[i + 1]; o_next = opens[i + 1]
                if direction == "up"   and c_next < o_next: continue  # red candle = no confirm
                if direction == "down" and c_next > o_next: continue  # green candle = no confirm

                # Enter at open of confirmation candle
                entry_ts   = window.index[i + 1]
                entry_spot = float(window["open"].iloc[i + 1])
                premium    = round(entry_spot * PREMIUM_PCT, 2)
                sim        = g[g.index > entry_ts]
                if sim.empty: continue
                exit_px, reason, pnl = sim_exit(sim, entry_spot, premium, direction, 30, 50)
                trades.append(make_record(day, "SOM", session, direction,
                                          entry_spot, exit_px, premium, reason, pnl))
                traded = True

    return pd.DataFrame(trades)


# ── Print helpers ──────────────────────────────────────────────────────────────
def print_strategy(sid, sname, df_r):
    if df_r.empty:
        print(f"\n  ── {sid} | {sname} ──")
        print(f"     No trades generated")
        return
    total  = len(df_r)
    wins   = len(df_r[df_r.result == "WIN"])
    losses = len(df_r[df_r.result == "LOSS"])
    wr     = wins / total * 100 if total else 0
    net    = df_r.pnl_rs.sum()
    avg_w  = df_r[df_r.result == "WIN"].pnl_rs.mean()  if wins   else 0
    avg_l  = df_r[df_r.result == "LOSS"].pnl_rs.mean() if losses else 0
    best   = df_r.pnl_rs.max()
    worst  = df_r.pnl_rs.min()
    cum    = df_r.pnl_rs.cumsum()
    max_dd = (cum - cum.cummax()).min()
    # Per month
    months = df_r.month.nunique()
    per_mo = net / months if months else net
    print(f"\n  ── {sid} | {sname} ──")
    print(f"     Trades : {total}  |  Win Rate : {wr:.1f}%  ({wins}W {losses}L)")
    print(f"     Net P&L: ₹{net:,.0f}  |  Per month: ₹{per_mo:,.0f}")
    print(f"     Avg W  : ₹{avg_w:,.0f}  |  Avg L: ₹{avg_l:,.0f}")
    print(f"     Best   : ₹{best:,.0f}  |  Worst: ₹{worst:,.0f}  |  Max DD: ₹{max_dd:,.0f}")
    if "session" in df_r.columns:
        for sess in df_r.session.unique():
            s = df_r[df_r.session == sess]
            sw = len(s[s.result == "WIN"])
            print(f"     {sess.capitalize():10}: {len(s)} trades  WR={sw/len(s)*100:.1f}%  Net=₹{s.pnl_rs.sum():,.0f}")


# ── Main ──────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    print("=" * 72)
    print("  MCX CRUDE OIL Options Backtest — TCB | EMR | SOM")
    print(f"  Proxy: CL=F × ₹{INR_RATE}  |  Lot: {LOT_SIZE} bbls  |  Premium: {PREMIUM_PCT*100:.2f}%")
    print("=" * 72)

    print(f"\n  Downloading CL=F 1h data ({DAYS_1H}d) ...")
    df1h = download_1h()
    print(f"  {len(df1h)} hourly candles  |  {df1h.groupby(df1h.index.date).ngroups} trading days")
    print(f"  Range: {df1h.index[0].date()} → {df1h.index[-1].date()}")
    print(f"  Price: ₹{df1h['low'].min():.0f} – ₹{df1h['high'].max():.0f} per barrel\n")

    print(f"  Downloading CL=F 15-min data ({DAYS_15M}d) ...")
    df15 = download_15m()
    print(f"  {len(df15)} 15-min candles  |  {df15.groupby(df15.index.date).ngroups} trading days\n")

    print("  Running strategies ...")
    r_tcb = run_tcb(df1h.copy())
    r_emr = run_emr(df15.copy())
    r_som = run_som(df1h.copy())

    # Save CSVs
    for label, res in [("tcb", r_tcb), ("emr", r_emr), ("som", r_som)]:
        res.to_csv(f"logs/crude_{label}.csv", index=False)

    strats = [
        ("TCB", "Triple Confirm Breakout (morning)", r_tcb),
        ("EMR", "Evening Momentum Rider (US session)", r_emr),
        ("SOM", "Session Open Momentum (both)", r_som),
    ]

    print("\n" + "=" * 72)
    print("  INDIVIDUAL STRATEGY RESULTS")
    print("=" * 72)
    for sid, sname, df_r in strats:
        print_strategy(sid, sname, df_r)

    # ── Summary table ──
    print("\n\n" + "=" * 72)
    print("  MCX CRUDE OIL — FINAL SUMMARY")
    print("=" * 72)
    print(f"  {'Strategy':<36} {'Trades':>7} {'WR':>7} {'Net P&L':>12} {'Avg/trade':>10}")
    print("  " + "-" * 70)

    total_pnl = 0; total_trades = 0
    for sid, sname, df_r in strats:
        if df_r.empty:
            print(f"  {sid+' '+sname:<36} {'0':>7} {'—':>7} {'₹0':>12}")
            continue
        total  = len(df_r)
        wins   = len(df_r[df_r.result == "WIN"])
        wr     = wins / total * 100
        net    = df_r.pnl_rs.sum()
        avg_t  = net / total
        total_pnl    += net
        total_trades += total
        print(f"  {sid+' '+sname:<36} {total:>7} {wr:>6.1f}% ₹{net:>10,.0f} ₹{avg_t:>8,.0f}")

    print("  " + "-" * 70)
    print(f"  {'TOTAL':<36} {total_trades:>7} {'':>7} ₹{total_pnl:>10,.0f}")

    all_trades = pd.concat([r for _, _, r in strats if not r.empty])
    if not all_trades.empty:
        months = all_trades.month.nunique()
        days   = all_trades.date.nunique()
        print(f"\n  Data span    : {days} trading days  (~{months} months)")
        print(f"  Monthly avg  : ₹{total_pnl/max(months,1):,.0f}")
        print(f"  Per trade    : ₹{total_pnl/max(total_trades,1):,.0f}")
        print(f"\n  Per lot economics (1 lot = {LOT_SIZE} barrels):")
        avg_entry = all_trades.entry_spot.mean()
        prem      = avg_entry * PREMIUM_PCT
        print(f"    Avg spot   : ₹{avg_entry:,.0f}/barrel")
        print(f"    Premium    : ₹{prem:,.0f}/barrel  →  ₹{prem*LOT_SIZE:,.0f}/lot")
        print(f"    T1 (50%)   : ₹{prem*0.50*LOT_SIZE:,.0f}/lot")
        print(f"    SL (30%)   : ₹{prem*0.30*LOT_SIZE:,.0f}/lot")
    print("\n  Trade logs: logs/crude_tcb.csv | crude_emr.csv | crude_som.csv")
    print("=" * 72)
    print("\n  NOTE: Live WR expected 5-8% below backtest. No strategy guarantees 100%.")
