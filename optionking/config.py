# OptionKing Bot — All settings in one place

# ── Shoonya API Credentials ──────────────────────────────────────────────────
SHOONYA_USER_ID     = "FN221320"
SHOONYA_PASSWORD    = "Sita@12345"
SHOONYA_TOTP_SECRET = "76SY6E73465365Y66RTY2F7HH5IMV345"
SHOONYA_VENDOR_CODE = "FN221320_U"
SHOONYA_API_SECRET  = "c4686df685119a087d6ce45659ac6363"
SHOONYA_IMEI        = "abc1234"

# ── Instruments ──────────────────────────────────────────────────────────────
# active_trade = True  → strategy signals fire for this instrument
# live_trade   = True  → real orders placed  |  False → paper trade only
# Plan: BANKNIFTY live now. NIFTY goes live 01-Jul-2026. Stocks remain paper.
INSTRUMENTS = {
    "NIFTY": {
        "display":      "Nifty 50",
        "index_symbol": "Nifty 50",
        "exchange":     "NSE",
        "nfo_symbol":   "NIFTY",
        "yf_ticker":    "^NSEI",
        "lot_size":     65,
        "strike_step":  50,
        "expiry_day":   3,        # Thursday
        "premium_pct":  0.0040,
        "orb_min":      35,
        "orb_max":      150,
        "s3_min":       60,
        "active_trade": True,
        "live_trade":   False,    # paper until 01-Jul-2026
    },
    "BANKNIFTY": {
        "display":      "Bank Nifty",
        "index_symbol": "Nifty Bank",
        "exchange":     "NSE",
        "nfo_symbol":   "BANKNIFTY",
        "yf_ticker":    "^NSEBANK",
        "lot_size":     30,
        "strike_step":  100,
        "expiry_day":   2,        # last Tuesday of month
        "premium_pct":  0.0120,
        "orb_min":      75,
        "orb_max":      200,
        "s3_min":       120,
        "active_trade": True,
        "live_trade":   True,     # LIVE trading active
    },
    "AXISBANK": {
        "display":      "Axis Bank",
        "index_symbol": "AXISBANK",
        "exchange":     "NSE",
        "nfo_symbol":   "AXISBANK",
        "yf_ticker":    "AXISBANK.NS",
        "lot_size":     625,
        "strike_step":  5,
        "expiry_day":   3,        # Monthly → last Thursday
        "premium_pct":  0.0060,
        "orb_min":      5,
        "orb_max":      25,
        "s3_min":       8,
        "active_trade": False,
        "live_trade":   False,
    },
    "SUNPHARMA": {
        "display":      "Sun Pharma",
        "index_symbol": "SUNPHARMA",
        "exchange":     "NSE",
        "nfo_symbol":   "SUNPHARMA",
        "yf_ticker":    "SUNPHARMA.NS",
        "lot_size":     350,
        "strike_step":  10,
        "expiry_day":   3,
        "premium_pct":  0.0060,
        "orb_min":      8,
        "orb_max":      40,
        "s3_min":       12,
        "active_trade": False,
        "live_trade":   False,
    },
    "HDFCBANK": {
        "display":      "HDFC Bank",
        "index_symbol": "HDFCBANK",
        "exchange":     "NSE",
        "nfo_symbol":   "HDFCBANK",
        "yf_ticker":    "HDFCBANK.NS",
        "lot_size":     550,
        "strike_step":  5,
        "expiry_day":   3,
        "premium_pct":  0.0060,
        "orb_min":      5,
        "orb_max":      25,
        "s3_min":       8,
        "active_trade": False,
        "live_trade":   False,
    },
}

# ── Order Settings ────────────────────────────────────────────────────────────
LOTS_PER_TRADE      = 1
PRODUCT_TYPE        = "M"       # M=NRML, I=MIS
PRICE_TYPE          = "LMT"
LIMIT_PRICE_BUFFER  = 0.02    # 2% above LTP for BUY, 2% below for SELL (ensures fill)
MAX_OPEN_TRADES     = 2         # across all strategies combined
TOP_N_STRIKES       = 10        # option chain strikes fetched on each side of ATM

# ── Hard Risk Limits ──────────────────────────────────────────────────────────
MAX_RISK_PER_TRADE_PCT  = 1.5   # % of capital
CAPITAL_INR             = 100000
MAX_DAILY_LOSS_PCT      = 3.0
MAX_DAILY_LOSS_INR      = CAPITAL_INR * MAX_DAILY_LOSS_PCT / 100
MAX_TRADES_PER_DAY      = 2

# ── Strategy 1 — ORB 15-min ───────────────────────────────────────────────────
S1_VIX_MIN              = 12.0
S1_VIX_MAX              = 22.0
S1_GAP_MAX_PCT          = 0.5
S1_RANGE_MAX_NIFTY      = 150      # pts — skip if wider
S1_RANGE_MIN_NIFTY      = 38       # pts — skip if narrower
S1_RANGE_MAX_BNIFTY     = 330
S1_RANGE_MIN_BNIFTY     = 85
S1_SL_PCT               = 30
S1_T1_PCT_BOOK          = 50       # book 50% at T1
S1_FORCE_EXIT_TIME      = "15:00"
S1_MAX_TRADES           = 1

# ── Strategy 2 — VWAP Reclaim ─────────────────────────────────────────────────
S2_START_TIME           = "10:00"
S2_END_TIME             = "14:00"
S2_MIN_CANDLES_ONE_SIDE = 4        # consecutive candles on one side of VWAP
S2_BODY_RATIO_MIN       = 0.60     # trigger candle body must be >60% of range
S2_VIX_MAX              = 22.0
S2_MAX_VWAP_CROSSES     = 3        # skip if crossed VWAP 3+ times today
S2_SL_PCT               = 25
S2_T1_BOOK_PCT          = 60
S2_MAX_TRADES           = 2

# ── Strategy 3 — First Hour Breakout ─────────────────────────────────────────
S3_FIRST_HOUR_END       = "10:15"
S3_CONSOL_LAST_BY       = "11:30"  # no consolidation formed by this time → skip
S3_CONSOL_RANGE_PCT     = 0.30     # candles must stay within 30% of 1H range
S3_CONSOL_CANDLES       = 5        # min consecutive candles in consolidation
S3_SL_MULT              = 1.0      # SL = opposite end of consolidation
S3_TARGET_MULT          = 1.5      # Target = 1.5x consolidation width
S3_FORCE_EXIT_TIME      = "14:45"

# ── Paper trade mode ─────────────────────────────────────────────────────────
# True  = signals fire, positions tracked, P&L logged — NO real orders sent
# False = live trading, real orders placed via Shoonya API
PAPER_TRADE             = False   # per-instrument live_trade flag controls each instrument
PREMIUM_PCT             = 0.0040   # 0.40% of spot — ATM option premium estimate

# ── Manual overrides (set before market open each day) ───────────────────────
SKIP_TODAY              = False    # set True on news/budget/RBI days
GIFT_NIFTY_PREV_CLOSE   = 0.0     # set manually each morning for gap calc
                                   # 0 = auto-skip gap strategies

# ── Strategy 10 — EMA Scalp ──────────────────────────────────────────────────
S10_START_TIME          = "09:30"
S10_END_TIME            = "14:00"
S10_FORCE_EXIT_TIME     = "14:30"
S10_EMA_FAST            = 9
S10_EMA_SLOW            = 21
S10_RSI_PERIOD          = 14
S10_RSI_MIN             = 35    # skip CE entry if RSI < 35
S10_RSI_MAX             = 65    # skip PE entry if RSI > 65
S10_VWAP_BAND_PCT       = 0.30  # price must be within 0.30% of VWAP
S10_SL_PCT              = 15    # SL = 15% of premium
S10_T1_PCT              = 25    # T1 = 25% of premium
S10_T1_BOOK_PCT         = 50    # book 50% at T1
S10_T2_PCT              = 40    # T2 (trailing) exit at 40%
S10_VIX_MAX             = 22.0
S10_MAX_TRADES_PER_DAY  = 3     # max scalp entries per instrument per day

# ── Squareoff / Resume ────────────────────────────────────────────────────────
SQUAREOFF_TIME          = "15:20"
RESUME_TIME             = "09:15"
