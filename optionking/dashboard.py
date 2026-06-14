"""
OptionKing — Full Graphical Dashboard
Run:  streamlit run dashboard.py
"""

import streamlit as st
import pandas as pd
import plotly.graph_objects as go
import plotly.express as px
from plotly.subplots import make_subplots
import subprocess, sys, os, json, signal, time, requests
from datetime import datetime
from pathlib import Path

# ── NSE OI helpers ────────────────────────────────────────────────────────────
NSE_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
    'Accept': '*/*',
    'Accept-Language': 'en-US,en;q=0.9',
    'Accept-Encoding': 'gzip, deflate, br',
    'Referer': 'https://www.nseindia.com/option-chain',
    'Connection': 'keep-alive',
}

@st.cache_data(ttl=300)
def fetch_option_chain(symbol: str):
    try:
        s = requests.Session()
        s.get('https://www.nseindia.com', headers=NSE_HEADERS, timeout=8)
        time.sleep(0.3)
        s.get('https://www.nseindia.com/option-chain', headers=NSE_HEADERS, timeout=8)
        time.sleep(0.3)
        url = f'https://www.nseindia.com/api/option-chain-indices?symbol={symbol}'
        r = s.get(url, headers=NSE_HEADERS, timeout=8)
        if r.status_code == 200:
            return r.json()
    except Exception:
        pass
    return None

def parse_oi(data):
    if not data: return None, None, None
    records = data.get('records', {}).get('data', [])
    spot    = data.get('records', {}).get('underlyingValue', 0)
    expiry  = data.get('records', {}).get('expiryDates', [''])[0]
    rows = []
    for rec in records:
        strike = rec.get('strikePrice', 0)
        ce = rec.get('CE', {}); pe = rec.get('PE', {})
        rows.append({
            'strike':    strike,
            'ce_oi':     ce.get('openInterest', 0),
            'ce_chg_oi': ce.get('changeinOpenInterest', 0),
            'ce_ltp':    ce.get('lastPrice', 0),
            'pe_oi':     pe.get('openInterest', 0),
            'pe_chg_oi': pe.get('changeinOpenInterest', 0),
            'pe_ltp':    pe.get('lastPrice', 0),
        })
    df = pd.DataFrame(rows).sort_values('strike').reset_index(drop=True)
    return df, float(spot), expiry

def compute_metrics(df, spot):
    if df is None or df.empty: return {}
    total_ce = df['ce_oi'].sum(); total_pe = df['pe_oi'].sum()
    pcr = round(total_pe / total_ce, 2) if total_ce > 0 else 0

    # Max pain
    pain = {}
    for s in df['strike']:
        ce_loss = ((df['strike'] - s).clip(lower=0) * df['ce_oi']).sum()
        pe_loss = ((s - df['strike']).clip(lower=0) * df['pe_oi']).sum()
        pain[s] = ce_loss + pe_loss
    max_pain_strike = min(pain, key=pain.get)

    # OI walls near spot (within 5%)
    near = df[(df['strike'] >= spot*0.95) & (df['strike'] <= spot*1.05)]
    resist = int(near.loc[near['ce_oi'].idxmax(), 'strike']) if not near.empty else 0
    support = int(near.loc[near['pe_oi'].idxmax(), 'strike']) if not near.empty else 0

    return {
        'pcr': pcr, 'total_ce': total_ce, 'total_pe': total_pe,
        'max_pain': int(max_pain_strike),
        'resistance': resist, 'support': support,
    }

st.set_page_config(
    page_title="OptionKing",
    page_icon="📈",
    layout="wide",
    initial_sidebar_state="expanded",
)


# ── Paths ─────────────────────────────────────────────────────────────────────
BASE      = Path(__file__).parent
CRED_FILE = BASE / "credentials.json"
PID_FILE  = BASE / "logs" / "bot.pid"
LOG_DIR   = BASE / "logs"

NIFTY_LOT = 65
BN_LOT    = 30

STRATEGY_NAMES  = {"S1_ORB":"S1 ORB Breakout","S2_VWAP":"S2 VWAP Reclaim",
                   "S3_RANGE":"S3 Range Breakout","S10_SCALP":"S10 EMA Scalp"}
STRATEGY_COLORS = {"S1_ORB":"#2196F3","S2_VWAP":"#9C27B0",
                   "S3_RANGE":"#4CAF50","S10_SCALP":"#FF9800"}

# ── Custom CSS ────────────────────────────────────────────────────────────────
st.markdown("""
<style>
  [data-testid="stSidebar"] { background: #0d1117; }
  .metric-card {
    background: #161b22; border-radius: 12px; padding: 16px 20px;
    border: 1px solid #30363d; margin-bottom: 8px;
  }
  .metric-card h3 { color:#8b949e; font-size:13px; margin:0; font-weight:500; }
  .metric-card p  { color:#f0f6fc; font-size:28px; margin:4px 0 0; font-weight:700; }
  .metric-card span { font-size:12px; color:#3fb950; }
  .status-on  { background:#1a3a1a; color:#3fb950; border:1px solid #3fb950;
                border-radius:6px; padding:4px 12px; font-size:13px; font-weight:600; }
  .status-off { background:#3a1a1a; color:#f85149; border:1px solid #f85149;
                border-radius:6px; padding:4px 12px; font-size:13px; font-weight:600; }
  .status-ok  { background:#1a2a3a; color:#58a6ff; border:1px solid #58a6ff;
                border-radius:6px; padding:4px 12px; font-size:13px; font-weight:600; }
  .trade-win  { color: #3fb950 !important; font-weight: 600; }
  .trade-loss { color: #f85149 !important; font-weight: 600; }
  div[data-testid="stForm"] { background:#161b22; border-radius:12px; padding:20px; border:1px solid #30363d; }
  .stButton>button { border-radius:8px; font-weight:600; }
</style>
""", unsafe_allow_html=True)

# ── Helpers ───────────────────────────────────────────────────────────────────
def load_credentials() -> dict:
    if CRED_FILE.exists():
        return json.loads(CRED_FILE.read_text())
    return {}

def save_credentials(creds: dict):
    CRED_FILE.write_text(json.dumps(creds, indent=2))

def is_bot_running() -> bool:
    if not PID_FILE.exists():
        return False
    try:
        pid = int(PID_FILE.read_text().strip())
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, ValueError, PermissionError):
        PID_FILE.unlink(missing_ok=True)
        return False

def start_bot() -> bool:
    if is_bot_running():
        return True
    try:
        proc = subprocess.Popen(
            [sys.executable, "main.py"],
            cwd=str(BASE),
            stdout=open(LOG_DIR / f"bot_stdout_{datetime.now().strftime('%Y%m%d')}.log", "a"),
            stderr=subprocess.STDOUT,
        )
        PID_FILE.write_text(str(proc.pid))
        return True
    except Exception as e:
        st.error(f"Failed to start bot: {e}")
        return False

def stop_bot() -> bool:
    if not PID_FILE.exists():
        return True
    try:
        pid = int(PID_FILE.read_text().strip())
        os.kill(pid, signal.SIGTERM)
        PID_FILE.unlink(missing_ok=True)
        return True
    except Exception as e:
        st.error(f"Failed to stop bot: {e}")
        return False

def patch_config(creds: dict):
    """Write credentials into config.py at runtime."""
    cfg_path = BASE / "config.py"
    text     = cfg_path.read_text()
    replacements = {
        'SHOONYA_USER_ID     = "YOUR_USER_ID"':    f'SHOONYA_USER_ID     = "{creds.get("user_id","")}"',
        'SHOONYA_PASSWORD    = "YOUR_PASSWORD"':   f'SHOONYA_PASSWORD    = "{creds.get("password","")}"',
        'SHOONYA_TOTP_SECRET = "YOUR_TOTP_SECRET"':f'SHOONYA_TOTP_SECRET = "{creds.get("totp_secret","")}"',
        'SHOONYA_VENDOR_CODE = "YOUR_VENDOR_CODE"':f'SHOONYA_VENDOR_CODE = "{creds.get("vendor_code","")}"',
        'SHOONYA_API_SECRET  = "YOUR_API_SECRET"': f'SHOONYA_API_SECRET  = "{creds.get("api_secret","")}"',
    }
    for old, new in replacements.items():
        text = text.replace(old, new)
    cfg_path.write_text(text)

def test_connection(creds: dict) -> tuple[bool, str]:
    """Test Shoonya connection using OAuth access token."""
    try:
        import yaml, requests as _req
        # Load access token from cred.yml (OAuth flow)
        cred_yml = BASE / "shoonya_oauth" / "cred.yml"
        if cred_yml.exists():
            oauth_creds = yaml.safe_load(cred_yml.read_text()) or {}
            access_token = str(oauth_creds.get("Access_token","")).strip()
            if access_token and access_token not in ("","#it will be auto picked"):
                # Test with UserDetails API
                uid = creds.get("user_id", oauth_creds.get("UID",""))
                r = _req.post(
                    "https://api.shoonya.com/NorenWClientAPI/UserDetails",
                    data=f'jData={{"uid":"{uid}"}}',
                    headers={"Content-Type":"application/x-www-form-urlencoded",
                             "Authorization": f"Bearer {access_token}"},
                    timeout=10
                )
                if r.status_code == 200:
                    data = r.json()
                    if data.get("stat") == "Ok" or "uname" in data:
                        name = data.get("uname", uid)
                        exch = data.get("exarr", [])
                        return True, f"Connected as {name} | Exchanges: {', '.join(exch[:4])}"
                    return False, data.get("emsg", "Connection failed")

        # Fallback: try generating new OAuth token
        sys.path.insert(0, str(BASE / "shoonya_oauth"))
        from api_helper import NorenApiPy
        patch_config(creds)
        if "auth" in sys.modules: del sys.modules["auth"]
        if "config" in sys.modules: del sys.modules["config"]
        from auth import get_session
        api = get_session()
        return True, f"Connected as {creds.get('user_id','FN221320')} via OAuth"

    except Exception as e:
        return False, f"Connection error: {str(e)[:100]}"

@st.cache_data(ttl=30)
def load_trades(prefix):
    files = {
        "NIFTY":     [f"logs/{prefix}_s1_nifty.csv", f"logs/{prefix}_s2_nifty.csv",
                      f"logs/{prefix}_s3_nifty.csv",  f"logs/{prefix}_s10_nifty.csv"],
        "BANKNIFTY": [f"logs/{prefix}_s1_bank_nifty.csv", f"logs/{prefix}_s2_bank_nifty.csv",
                      f"logs/{prefix}_s3_bank_nifty.csv",  f"logs/{prefix}_s10_bank_nifty.csv"],
    }
    dfs = []
    for inst, flist in files.items():
        lot = NIFTY_LOT if inst == "NIFTY" else BN_LOT
        for f in flist:
            if os.path.exists(f):
                df = pd.read_csv(f)
                df["instrument"] = inst
                df["pnl_rs"]     = (df["pnl_pts"] * lot).round(0)
                df["result"]     = df["pnl_rs"].apply(lambda x: "WIN" if x > 0 else "LOSS")
                dfs.append(df)
    if not dfs:
        return pd.DataFrame()
    all_t = pd.concat(dfs, ignore_index=True)
    all_t["date"] = pd.to_datetime(all_t["date"])
    all_t["strategy_name"] = all_t["strategy"].map(STRATEGY_NAMES).fillna(all_t["strategy"])
    return all_t.sort_values("date").reset_index(drop=True)

def read_today_log() -> list[str]:
    log_file = LOG_DIR / f"optionking_{datetime.now().strftime('%Y%m%d')}.log"
    if not log_file.exists():
        return []
    lines = log_file.read_text().splitlines()
    return lines[-60:]

def parse_live_trades() -> list[dict]:
    """Extract BUY / SELL events from today's live log."""
    trades = []
    for log_file in sorted(LOG_DIR.glob(f"optionking*{datetime.now().strftime('%Y%m%d')}*.log")):
        for line in log_file.read_text().splitlines():
            if "BUY " in line and "qty=" in line and "price=" in line:
                try:
                    ts    = line.split("  ")[0].strip()
                    rest  = line.split("BUY ")[1]
                    parts = rest.split()
                    sym   = parts[0]
                    qty   = int(parts[1].replace("qty=",""))
                    price = float(parts[2].replace("price=",""))
                    strat = next((p.replace("[","").replace("]","") for p in parts if "[" in p), "—")
                    trades.append({"time": ts[-8:][:5], "action": "BUY", "symbol": sym,
                                   "qty": qty, "price": price, "strategy": strat,
                                   "pnl": None, "reason": ""})
                except Exception:
                    pass
            elif "SELL " in line and "qty=" in line and "reason=" in line:
                try:
                    ts    = line.split("  ")[0].strip()
                    rest  = line.split("SELL ")[1]
                    parts = rest.split()
                    sym   = parts[0]
                    qty   = int(parts[1].replace("qty=",""))
                    reason= next((p.replace("reason=","") for p in parts if "reason=" in p), "")
                    trades.append({"time": ts[-8:][:5], "action": "SELL", "symbol": sym,
                                   "qty": qty, "price": None, "strategy": "—",
                                   "pnl": None, "reason": reason})
                except Exception:
                    pass
    return trades

def get_shoonya_pnl() -> dict:
    """Fetch realized + unrealized P&L from Shoonya positions."""
    result = {"realized": 0.0, "unrealized": 0.0, "positions": [], "ok": False}
    try:
        import sys as _s
        _s.path.insert(0, str(BASE))
        if "auth"   in _s.modules: del _s.modules["auth"]
        if "config" in _s.modules: del _s.modules["config"]
        from auth import get_session
        api = get_session()
        pos = api.get_positions()
        if pos and isinstance(pos, list):
            result["ok"] = True
            for p in pos:
                rpnl = float(p.get("rpnl", 0) or 0)
                urmtom = float(p.get("urmtom", 0) or 0)
                result["realized"]   += rpnl
                result["unrealized"] += urmtom
                netqty = int(p.get("netqty", 0) or 0)
                if netqty != 0:
                    result["positions"].append({
                        "symbol":  p.get("tsym", "?"),
                        "netqty":  netqty,
                        "avgprice":float(p.get("netavgprc", 0) or 0),
                        "ltp":     float(p.get("lp", 0) or 0),
                        "m2m":     urmtom,
                    })
    except Exception:
        pass
    return result

# ── Sidebar navigation ────────────────────────────────────────────────────────
creds    = load_credentials()
bot_live = is_bot_running()

with st.sidebar:
    st.markdown("## 📈 OptionKing")
    st.markdown("---")

    # ── Streaming live price ticker ───────────────────────────────────────────
    @st.fragment(run_every=3)
    def _live_ticker():
        _now = datetime.now()
        _in_market = (
            _now.replace(hour=9,  minute=15, second=0, microsecond=0) <= _now <=
            _now.replace(hour=15, minute=30, second=0, microsecond=0)
        )
        if _in_market:
            try:
                sys.path.insert(0, str(BASE))
                from market_data import get_index_ltp
                _n  = get_index_ltp("NIFTY")
                _bn = get_index_ltp("BANKNIFTY")
                if _n and _bn:
                    st.markdown(f"""
                    <div style='background:#0d2818;border:1px solid #3fb950;border-radius:10px;
                                padding:12px 16px;margin-bottom:4px'>
                      <div style='color:#8b949e;font-size:11px;font-weight:500;margin-bottom:6px;
                                  letter-spacing:0.5px'>⚡ LIVE MARKET</div>
                      <div style='display:flex;justify-content:space-between;align-items:baseline'>
                        <span style='color:#8b949e;font-size:12px;font-weight:600'>NIFTY</span>
                        <span style='color:#f0f6fc;font-size:22px;font-weight:800'>₹{_n:,.2f}</span>
                      </div>
                      <div style='display:flex;justify-content:space-between;align-items:baseline;margin-top:6px'>
                        <span style='color:#8b949e;font-size:12px;font-weight:600'>BANKNIFTY</span>
                        <span style='color:#f0f6fc;font-size:22px;font-weight:800'>₹{_bn:,.2f}</span>
                      </div>
                      <div style='color:#3fb950;font-size:10px;margin-top:6px;text-align:right'>
                        ● streaming  {_now.strftime("%H:%M:%S")}
                      </div>
                    </div>
                    """, unsafe_allow_html=True)
            except Exception:
                st.caption("⚠️ Price fetch error")
        else:
            st.markdown("""
            <div style='background:#161b22;border:1px solid #30363d;border-radius:10px;
                        padding:12px 16px;margin-bottom:4px;text-align:center'>
              <div style='color:#8b949e;font-size:11px'>MARKET CLOSED</div>
              <div style='color:#484f58;font-size:11px;margin-top:2px'>Opens 09:15 IST</div>
            </div>
            """, unsafe_allow_html=True)

    _live_ticker()
    st.markdown("---")

    try:
        if "config" in sys.modules: del sys.modules["config"]
        import config as _sc
        _paper = _sc.PAPER_TRADE
    except: _paper = True

    bot_badge   = '<span class="status-on">● LIVE</span>' if bot_live else '<span class="status-off">● STOPPED</span>'
    conn_badge  = '<span class="status-ok">● CONNECTED</span>' if creds else '<span class="status-off">● NOT SET</span>'
    paper_badge = '<span class="status-ok">● PAPER</span>' if _paper else '<span style="background:#1a3a1a;color:#3fb950;border:1px solid #3fb950;border-radius:6px;padding:4px 12px;font-size:13px;font-weight:600">● REAL $</span>'
    st.markdown(f"Bot: {bot_badge}", unsafe_allow_html=True)
    st.markdown(f"API: {conn_badge}", unsafe_allow_html=True)
    st.markdown(f"Mode: {paper_badge}", unsafe_allow_html=True)
    st.markdown("---")

    page = st.radio(
        "Navigation",
        ["🔐 Connect", "📊 Backtest", "🤖 Live Trading", "📈 OI & PCR", "⚙️ Settings"],
        label_visibility="collapsed",
    )
    st.markdown("---")
    st.caption(f"Nifty: {NIFTY_LOT} Rs/pt | BankNifty: {BN_LOT} Rs/pt")
    st.caption(f"v1.0 | {datetime.now().strftime('%d %b %Y')}")

# ═══════════════════════════════════════════════════════════════════════════════
#  PAGE 1 — CONNECT
# ═══════════════════════════════════════════════════════════════════════════════
if page == "🔐 Connect":
    st.title("🔐 API Connection Setup")
    st.caption("Enter your Shoonya (Finvasia) API credentials. Saved securely on your local machine only.")

    col1, col2 = st.columns([1.2, 1])

    with col1:
        st.subheader("Shoonya Credentials")
        with st.form("creds_form"):
            user_id     = st.text_input("User ID",       value=creds.get("user_id",""),       placeholder="FA12345")
            password    = st.text_input("Password",      value=creds.get("password",""),      type="password", placeholder="Your login password")
            totp_secret = st.text_input("TOTP Secret",   value=creds.get("totp_secret",""),   type="password", placeholder="From Shoonya app → API → TOTP secret")
            vendor_code = st.text_input("Vendor Code",   value=creds.get("vendor_code",""),   placeholder="Provided by Shoonya")
            api_secret  = st.text_input("API Secret",    value=creds.get("api_secret",""),    type="password", placeholder="SHA256 of API key + password")
            imei        = st.text_input("IMEI",          value=creds.get("imei","abc1234"),   placeholder="abc1234")

            col_s, col_t = st.columns(2)
            save_btn = col_s.form_submit_button("💾 Save", use_container_width=True, type="primary")
            test_btn = col_t.form_submit_button("🔌 Test Connection", use_container_width=True)

        if save_btn or test_btn:
            new_creds = {
                "user_id": user_id, "password": password, "totp_secret": totp_secret,
                "vendor_code": vendor_code, "api_secret": api_secret, "imei": imei,
            }
            if not all([user_id, password, totp_secret, vendor_code, api_secret]):
                st.error("Please fill in all required fields.")
            else:
                save_credentials(new_creds)
                patch_config(new_creds)
                st.success("✅ Credentials saved!")
                if test_btn:
                    with st.spinner("Testing connection to Shoonya..."):
                        ok, msg = test_connection(new_creds)
                    if ok:
                        st.success(f"✅ {msg}")
                    else:
                        st.error(f"❌ {msg}")
                st.cache_data.clear()

    with col2:
        st.subheader("How to get credentials")
        st.markdown("""
**Step 1 — Enable API on Shoonya:**
1. Login to [shoonya.com](https://shoonya.com)
2. Go to **Profile → API**
3. Click **Enable API**
4. Scan QR code or copy the **TOTP Secret**

**Step 2 — Vendor Code & API Secret:**
- Contact Shoonya support or your RM
- They will provide `Vendor Code` and `API Secret`

**Step 3 — IMEI:**
- Any unique string (default: `abc1234`)
- Used to identify your device

---
**Security note:**
Credentials are saved to `credentials.json` on your local machine and never sent anywhere.
""")
        st.info("💡 After saving, click **Test Connection** to verify your credentials work.")

        # Show TOTP preview
        if creds.get("totp_secret"):
            try:
                import pyotp
                totp_now = pyotp.TOTP(creds["totp_secret"]).now()
                st.markdown(f"**Current TOTP:** `{totp_now}` *(refreshes every 30s)*")
            except:
                pass

# ═══════════════════════════════════════════════════════════════════════════════
#  PAGE 2 — BACKTEST DASHBOARD
# ═══════════════════════════════════════════════════════════════════════════════
elif page == "📊 Backtest":
    st.title("📊 Backtest Results")

    col_ctrl1, col_ctrl2, col_ctrl3, col_ctrl4 = st.columns([1,1,1,2])
    period      = col_ctrl1.radio("Period", [30, 180], horizontal=True, format_func=lambda x: f"{x}d")
    inst_filter = col_ctrl2.selectbox("Instrument", ["Both","NIFTY","BANKNIFTY"], label_visibility="hidden")
    prefix      = "backtest30" if period == 30 else "backtest180"

    with col_ctrl3:
        run_col1, run_col2 = st.columns(2)
        if run_col1.button("▶ Run 30d", use_container_width=True):
            with st.spinner("Running 30-day backtest..."):
                r = subprocess.run([sys.executable,"backtest_30d.py","BOTH"], cwd=str(BASE),
                                   capture_output=True, text=True)
            st.cache_data.clear()
            st.success("30d done!" if r.returncode==0 else "Error")
        if run_col2.button("▶ Run 180d", use_container_width=True):
            with st.spinner("Running 180-day backtest (2-3 min)..."):
                r = subprocess.run([sys.executable,"backtest_180d.py","BOTH"], cwd=str(BASE),
                                   capture_output=True, text=True)
            st.cache_data.clear()
            st.success("180d done!" if r.returncode==0 else "Error")

    df_all = load_trades(prefix)
    if df_all.empty:
        st.warning("No data. Click **Run 30d** or **Run 180d** to generate.")
        st.stop()

    df = df_all if inst_filter=="Both" else df_all[df_all["instrument"]==inst_filter].copy()

    # ── Summary metrics ──────────────────────────────────────────────────────
    total_pnl = df["pnl_rs"].sum()
    total_tr  = len(df)
    wins      = (df["result"]=="WIN").sum()
    losses    = (df["result"]=="LOSS").sum()
    wr        = wins/total_tr*100 if total_tr else 0
    avg_win   = df.loc[df["result"]=="WIN","pnl_rs"].mean() if wins else 0
    avg_loss  = df.loc[df["result"]=="LOSS","pnl_rs"].mean() if losses else 0

    m1,m2,m3,m4,m5,m6 = st.columns(6)
    m1.metric("Total P&L",   f"₹{total_pnl:,.0f}")
    m2.metric("Trades",      total_tr)
    m3.metric("Win Rate",    f"{wr:.1f}%",   f"{wins}W / {losses}L")
    m4.metric("Avg Win",     f"₹{avg_win:,.0f}")
    m5.metric("Avg Loss",    f"₹{avg_loss:,.0f}")
    m6.metric("Best Day",    f"₹{df.groupby('date')['pnl_rs'].sum().max():,.0f}")
    st.divider()

    # ── Row 1: P&L Curve + Strategy Bar ─────────────────────────────────────
    c1, c2 = st.columns([3,2])
    with c1:
        st.subheader("Cumulative P&L")
        fig = go.Figure()
        for strat, grp in df.groupby("strategy"):
            grp  = grp.sort_values("date")
            fig.add_trace(go.Scatter(
                x=grp["date"], y=grp["pnl_rs"].cumsum(), mode="lines+markers",
                name=STRATEGY_NAMES.get(strat,strat),
                line=dict(color=STRATEGY_COLORS.get(strat,"#888"),width=2),
                marker=dict(size=4),
                hovertemplate="%{x|%d %b}<br>₹%{y:,.0f}<extra></extra>",
            ))
        daily_cum = df.groupby("date")["pnl_rs"].sum().cumsum().reset_index()
        fig.add_trace(go.Scatter(x=daily_cum["date"],y=daily_cum["pnl_rs"],mode="lines",
            name="Combined",line=dict(color="white",width=3,dash="dot"),
            hovertemplate="%{x|%d %b}<br>Combined ₹%{y:,.0f}<extra></extra>"))
        fig.update_layout(height=320,paper_bgcolor="rgba(0,0,0,0)",plot_bgcolor="rgba(0,0,0,0)",
            yaxis=dict(gridcolor="rgba(255,255,255,0.08)",tickprefix="₹"),
            xaxis=dict(gridcolor="rgba(255,255,255,0.08)"),
            legend=dict(orientation="h",y=-0.25),margin=dict(l=10,r=10,t=10,b=10))
        st.plotly_chart(fig, use_container_width=True)

    with c2:
        st.subheader("P&L by Strategy")
        sp = df.groupby("strategy").agg(pnl=("pnl_rs","sum"),trades=("pnl_rs","count"),
            wins=("result",lambda x:(x=="WIN").sum())).reset_index()
        sp["wr"]   = (sp["wins"]/sp["trades"]*100).round(1)
        sp["name"] = sp["strategy"].map(STRATEGY_NAMES).fillna(sp["strategy"])
        sp["color"]= sp["strategy"].map(STRATEGY_COLORS).fillna("#888")
        sp = sp.sort_values("pnl",ascending=True)
        fig2 = go.Figure(go.Bar(x=sp["pnl"],y=sp["name"],orientation="h",
            marker_color=sp["color"],
            text=sp.apply(lambda r:f"₹{r['pnl']:,.0f}  {r['wr']:.0f}%WR",axis=1),
            textposition="outside",
            hovertemplate="%{y}<br>₹%{x:,.0f}<extra></extra>"))
        fig2.update_layout(height=320,paper_bgcolor="rgba(0,0,0,0)",plot_bgcolor="rgba(0,0,0,0)",
            xaxis=dict(gridcolor="rgba(255,255,255,0.08)",tickprefix="₹"),
            yaxis=dict(gridcolor="rgba(255,255,255,0.08)"),
            margin=dict(l=10,r=130,t=10,b=10))
        st.plotly_chart(fig2, use_container_width=True)

    # ── Row 2: Win Rate Gauges + Daily P&L ───────────────────────────────────
    c3, c4 = st.columns([2,3])
    with c3:
        st.subheader("Win Rate by Strategy")
        fig3 = make_subplots(rows=2,cols=2,specs=[[{"type":"indicator"}]*2]*2,
            subplot_titles=list(STRATEGY_NAMES.values()))
        pos = [(1,1),(1,2),(2,1),(2,2)]
        for idx,strat in enumerate(STRATEGY_NAMES):
            sub  = df[df["strategy"]==strat]
            rate = (sub["result"]=="WIN").sum()/len(sub)*100 if len(sub) else 0
            r,c  = pos[idx]
            fig3.add_trace(go.Indicator(mode="gauge+number",value=rate,
                number={"suffix":"%","font":{"size":16}},
                gauge=dict(axis=dict(range=[0,100]),
                    bar=dict(color=STRATEGY_COLORS.get(strat,"#888")),
                    steps=[dict(range=[0,60],color="rgba(248,81,73,0.15)"),
                           dict(range=[60,83],color="rgba(255,200,0,0.15)"),
                           dict(range=[83,100],color="rgba(63,185,80,0.15)")],
                    threshold=dict(line=dict(color="white",width=2),value=83)),
            ),row=r,col=c)
        fig3.update_layout(height=300,paper_bgcolor="rgba(0,0,0,0)",
            margin=dict(l=10,r=10,t=30,b=10),font=dict(color="white"))
        st.plotly_chart(fig3, use_container_width=True)

    with c4:
        st.subheader("Daily P&L")
        daily = df.groupby("date")["pnl_rs"].sum().reset_index()
        daily["color"] = daily["pnl_rs"].apply(lambda x:"#3fb950" if x>=0 else "#f85149")
        fig4 = go.Figure(go.Bar(x=daily["date"],y=daily["pnl_rs"],marker_color=daily["color"],
            hovertemplate="%{x|%d %b}<br>₹%{y:,.0f}<extra></extra>"))
        fig4.add_hline(y=0,line_color="white",line_width=1,opacity=0.2)
        fig4.update_layout(height=300,paper_bgcolor="rgba(0,0,0,0)",plot_bgcolor="rgba(0,0,0,0)",
            yaxis=dict(gridcolor="rgba(255,255,255,0.08)",tickprefix="₹"),
            xaxis=dict(gridcolor="rgba(255,255,255,0.08)"),margin=dict(l=10,r=10,t=10,b=10))
        st.plotly_chart(fig4, use_container_width=True)

    # ── Row 3: Instrument split + Monthly ────────────────────────────────────
    c5,c6 = st.columns([1,2])
    with c5:
        st.subheader("Nifty vs BankNifty")
        ip = df.groupby("instrument")["pnl_rs"].sum().reset_index()
        fig5 = go.Figure(go.Pie(labels=ip["instrument"],values=ip["pnl_rs"].abs(),
            hole=0.5,marker_colors=["#2196F3","#FF9800"],textinfo="label+percent",
            hovertemplate="%{label}<br>₹%{value:,.0f}<extra></extra>"))
        fig5.update_layout(height=260,paper_bgcolor="rgba(0,0,0,0)",
            margin=dict(l=10,r=10,t=10,b=10),showlegend=False)
        st.plotly_chart(fig5, use_container_width=True)

    with c6:
        st.subheader("Monthly P&L")
        df["month"] = df["date"].dt.to_period("M").astype(str)
        mon = df.groupby(["month","instrument"])["pnl_rs"].sum().reset_index()
        fig6 = px.bar(mon,x="month",y="pnl_rs",color="instrument",barmode="group",
            color_discrete_map={"NIFTY":"#2196F3","BANKNIFTY":"#FF9800"})
        fig6.update_layout(height=260,paper_bgcolor="rgba(0,0,0,0)",plot_bgcolor="rgba(0,0,0,0)",
            yaxis=dict(gridcolor="rgba(255,255,255,0.08)",tickprefix="₹"),
            xaxis=dict(gridcolor="rgba(255,255,255,0.08)"),
            margin=dict(l=10,r=10,t=10,b=10),legend=dict(orientation="h",y=-0.35))
        st.plotly_chart(fig6, use_container_width=True)

    # ── Trade log ─────────────────────────────────────────────────────────────
    st.divider()
    st.subheader("Trade Log")
    tf1,tf2,tf3 = st.columns(3)
    f_s = tf1.multiselect("Strategy",list(STRATEGY_NAMES.keys()),list(STRATEGY_NAMES.keys()),
                           format_func=lambda x:STRATEGY_NAMES.get(x,x))
    f_i = tf2.multiselect("Instrument",["NIFTY","BANKNIFTY"],["NIFTY","BANKNIFTY"])
    f_r = tf3.multiselect("Result",["WIN","LOSS"],["WIN","LOSS"])
    fd  = df[df["strategy"].isin(f_s)&df["instrument"].isin(f_i)&df["result"].isin(f_r)].copy()
    fd["Date"]       = fd["date"].dt.strftime("%d %b %Y")
    fd["Strategy"]   = fd["strategy"].map(STRATEGY_NAMES).fillna(fd["strategy"])
    fd["P&L (₹)"]   = fd["pnl_rs"].apply(lambda x:f"₹{x:>+,.0f}")
    fd["Result"]     = fd["result"].apply(lambda x:"✓ WIN" if x=="WIN" else "✗ LOSS")
    fd["Exit"]       = fd["exit_reason"]
    disp = fd[["Date","Strategy","instrument","direction","entry_spot","exit_spot","pnl_pts","P&L (₹)","Result","Exit"]]
    disp.columns = ["Date","Strategy","Inst","Dir","Entry","Exit Spot","Pts","P&L","Result","Exit Reason"]
    def color_row(r):
        c = "rgba(63,185,80,0.12)" if "WIN" in str(r["Result"]) else "rgba(248,81,73,0.12)"
        return [f"background-color:{c}"]*len(r)
    st.dataframe(disp.style.apply(color_row,axis=1),use_container_width=True,height=380)
    t1,t2,t3 = st.columns(3)
    t1.metric("Filtered Trades",len(fd))
    t2.metric("Filtered P&L",f"₹{fd['pnl_rs'].sum():,.0f}")
    t3.metric("Filtered WR",f"{(fd['result']=='WIN').sum()/len(fd)*100:.1f}%" if len(fd) else "—")

# ═══════════════════════════════════════════════════════════════════════════════
#  PAGE 3 — LIVE TRADING
# ═══════════════════════════════════════════════════════════════════════════════
elif page == "🤖 Live Trading":
    try:
        if "config" in sys.modules: del sys.modules["config"]
        import config as _lc; _is_paper = _lc.PAPER_TRADE
    except: _is_paper = True

    if _is_paper:
        st.title("🧪 Live Trading — PAPER MODE")
        st.info("**Paper trade mode is ON.** The bot runs all strategies and tracks P&L — but places NO real orders. Switch to live in ⚙️ Settings when ready.")
    else:
        st.title("🤖 Live Automated Trading — 💸 REAL MONEY")
        st.warning("**Live trading is ACTIVE.** Real orders are being placed via Shoonya API.")

    running = is_bot_running()

    # ── Bot control ───────────────────────────────────────────────────────────
    st.subheader("Bot Control")
    bc1,bc2,bc3,bc4 = st.columns([1,1,1,3])

    if running:
        bc1.markdown('<div style="background:#1a3a1a;border:1px solid #3fb950;border-radius:10px;'
                     'padding:16px;text-align:center"><h2 style="color:#3fb950;margin:0">● LIVE</h2>'
                     '<p style="color:#8b949e;margin:4px 0 0;font-size:13px">Bot is running</p></div>',
                     unsafe_allow_html=True)
        if bc2.button("⏹ Stop Bot", use_container_width=True, type="primary"):
            if stop_bot():
                st.success("Bot stopped.")
                time.sleep(1); st.rerun()
    else:
        bc1.markdown('<div style="background:#3a1a1a;border:1px solid #f85149;border-radius:10px;'
                     'padding:16px;text-align:center"><h2 style="color:#f85149;margin:0">● STOPPED</h2>'
                     '<p style="color:#8b949e;margin:4px 0 0;font-size:13px">Bot is not running</p></div>',
                     unsafe_allow_html=True)
        if not creds:
            bc2.warning("Set API credentials first")
        else:
            if bc2.button("▶ Start Bot", use_container_width=True, type="primary"):
                if start_bot():
                    st.success("Bot started!")
                    time.sleep(2); st.rerun()

    if bc3.button("🔄 Refresh", use_container_width=True):
        st.cache_data.clear(); st.rerun()

    st.divider()

    # ── Active strategies ─────────────────────────────────────────────────────
    st.subheader("Active Strategies")
    s1,s2,s3,s4 = st.columns(4)
    for col, (name, desc, wr, tf) in zip(
        [s1,s2,s3,s4],
        [("S1 ORB Breakout","1h candle | All instruments","83–90%","9:15–13:00"),
         ("S2 VWAP Reclaim","1h candle | All instruments","83–88%","9:45–14:00"),
         ("S3 Range Breakout","1h candle | All instruments","88–94%","9:15–13:00"),
         ("S10 EMA Scalp","5m candle | All instruments","80–100%","9:30–14:30")],
    ):
        col.markdown(f"""
        <div class="metric-card">
          <h3>{name}</h3>
          <p style="font-size:16px;margin:6px 0">{desc}</p>
          <span>WR: {wr} | {tf}</span>
        </div>""", unsafe_allow_html=True)

    st.divider()

    # ── Instrument auto-trade status ──────────────────────────────────────────
    st.subheader("🎯 Instrument Auto-Trade Status")
    try:
        if "config" in sys.modules: del sys.modules["config"]
        import config as _cfg
        inst_cols = st.columns(len(_cfg.INSTRUMENTS))
        for idx, (key, icfg) in enumerate(_cfg.INSTRUMENTS.items()):
            active = icfg.get("active_trade", False)
            color  = "#1a3a1a" if active else "#2a1a1a"
            border = "#3fb950" if active else "#484f58"
            status = "🟢 AUTO TRADE ON" if active else "⭕ Monitor Only"
            inst_cols[idx].markdown(f"""
            <div style='background:{color};border:1px solid {border};border-radius:10px;
                        padding:14px;text-align:center'>
              <div style='font-size:17px;font-weight:700;color:#f0f6fc'>{icfg['display']}</div>
              <div style='font-size:11px;color:#8b949e;margin:4px 0'>
                Lot {icfg['lot_size']} | ₹{icfg['lot_size']} | Step {icfg['strike_step']}
              </div>
              <div style='font-size:12px;font-weight:600;color:{"#3fb950" if active else "#8b949e"}'>{status}</div>
            </div>""", unsafe_allow_html=True)
        st.caption("Change auto-trade selection in ⚙️ Settings → Instrument Auto-Trade Selection")
    except Exception as e:
        st.warning(f"Could not load instrument config: {e}")

    st.divider()

    # ── Running P&L + Trade Notifications — streaming ─────────────────────────
    @st.fragment(run_every=5)
    def _pnl_stream():
        _now = datetime.now()
        pnl_data     = get_shoonya_pnl()
        total_pnl    = pnl_data["realized"] + pnl_data["unrealized"]
        pnl_color    = "#3fb950" if total_pnl >= 0 else "#f85149"
        pnl_sign     = "▲" if total_pnl >= 0 else "▼"
        real_color   = "#3fb950" if pnl_data["realized"] >= 0 else "#f85149"
        unreal_color = "#58a6ff" if pnl_data["unrealized"] >= 0 else "#f85149"

        st.subheader(f"💰 Running P&L — {_now.strftime('%d %b %Y  %H:%M:%S')}")
        st.markdown(f"""
        <div style='background:#161b22;border:1px solid #30363d;border-radius:14px;padding:20px 24px;margin-bottom:12px'>
          <div style='display:flex;align-items:center;gap:32px;flex-wrap:wrap'>
            <div>
              <div style='color:#8b949e;font-size:12px;font-weight:500;margin-bottom:4px'>TOTAL P&L TODAY</div>
              <div style='color:{pnl_color};font-size:40px;font-weight:800;letter-spacing:-1px'>
                {pnl_sign} ₹{abs(total_pnl):,.0f}
              </div>
            </div>
            <div style='border-left:1px solid #30363d;padding-left:32px'>
              <div style='color:#8b949e;font-size:12px;margin-bottom:4px'>Realized</div>
              <div style='color:{real_color};font-size:24px;font-weight:700'>₹{pnl_data["realized"]:+,.0f}</div>
            </div>
            <div style='border-left:1px solid #30363d;padding-left:32px'>
              <div style='color:#8b949e;font-size:12px;margin-bottom:4px'>Unrealized (MTM)</div>
              <div style='color:{unreal_color};font-size:24px;font-weight:700'>₹{pnl_data["unrealized"]:+,.0f}</div>
            </div>
            <div style='border-left:1px solid #30363d;padding-left:32px'>
              <div style='color:#8b949e;font-size:12px;margin-bottom:4px'>Open Positions</div>
              <div style='color:#f0f6fc;font-size:24px;font-weight:700'>{len(pnl_data["positions"])}</div>
            </div>
            <div style='border-left:1px solid #30363d;padding-left:32px'>
              <div style='color:#8b949e;font-size:12px;margin-bottom:4px'>Source</div>
              <div style='color:{"#3fb950" if pnl_data["ok"] else "#f85149"};font-size:13px;font-weight:600'>
                {"● Shoonya Live" if pnl_data["ok"] else "● API Unavailable"}
              </div>
            </div>
            <div style='border-left:1px solid #30363d;padding-left:32px'>
              <div style='color:#8b949e;font-size:10px'>streaming</div>
              <div style='color:#3fb950;font-size:11px;font-weight:600'>⚡ {_now.strftime("%H:%M:%S")}</div>
            </div>
          </div>
        </div>
        """, unsafe_allow_html=True)

        # Open positions table
        if pnl_data["positions"]:
            st.markdown("**Open Positions**")
            pos_rows = []
            for p in pnl_data["positions"]:
                pos_rows.append({
                    "Symbol":    p["symbol"],
                    "Qty":       p["netqty"],
                    "Avg Price": f"₹{p['avgprice']:.2f}",
                    "LTP":       f"₹{p['ltp']:.2f}",
                    "M2M":       f"₹{p['m2m']:+,.0f}",
                })
            st.dataframe(pd.DataFrame(pos_rows), use_container_width=True, hide_index=True)

        # Daily loss gauge
        try:
            if "config" in sys.modules: del sys.modules["config"]
            import config as _rc
            max_loss  = _rc.MAX_DAILY_LOSS_INR
            used_pct  = min(abs(min(total_pnl, 0)) / max_loss * 100, 100) if total_pnl < 0 else 0
            bar_color = "#f85149" if used_pct > 75 else ("#ffa500" if used_pct > 40 else "#3fb950")
            st.markdown(f"""
            <div style='margin-top:8px'>
              <div style='display:flex;justify-content:space-between;margin-bottom:4px'>
                <span style='color:#8b949e;font-size:12px'>Daily Loss Limit Used</span>
                <span style='color:{bar_color};font-size:12px;font-weight:600'>{used_pct:.1f}%  (max ₹{max_loss:,.0f})</span>
              </div>
              <div style='background:#21262d;border-radius:4px;height:8px'>
                <div style='background:{bar_color};width:{used_pct}%;height:8px;border-radius:4px;transition:width 0.3s'></div>
              </div>
            </div>
            """, unsafe_allow_html=True)
        except Exception:
            pass

        st.divider()

        # Trade notifications
        st.subheader("🔔 Trade Notifications")
        live_trades = parse_live_trades()
        if not live_trades:
            st.markdown("""
            <div style='background:#161b22;border:1px dashed #30363d;border-radius:12px;
                        padding:24px;text-align:center;color:#8b949e'>
              <div style='font-size:28px;margin-bottom:8px'>📭</div>
              <div style='font-size:14px'>No trades fired yet today.</div>
              <div style='font-size:12px;margin-top:4px'>Notifications will appear here instantly when a strategy fires.</div>
            </div>
            """, unsafe_allow_html=True)
        else:
            for t in reversed(live_trades):
                is_buy       = t["action"] == "BUY"
                bg           = "#0d2818" if is_buy else "#1a0a0a"
                border       = "#3fb950" if is_buy else "#f85149"
                icon         = "🟢" if is_buy else "🔴"
                action_label = "ENTRY" if is_buy else "EXIT"
                price_str    = f"@ ₹{t['price']:.2f}" if t["price"] else ""
                reason_str   = f"[{t['reason'].upper()}]" if t.get("reason") else ""
                st.markdown(f"""
                <div style='background:{bg};border:1px solid {border};border-radius:10px;
                            padding:14px 18px;margin-bottom:8px;display:flex;align-items:center;gap:16px'>
                  <div style='font-size:24px'>{icon}</div>
                  <div style='flex:1'>
                    <div style='display:flex;align-items:center;gap:10px'>
                      <span style='color:#f0f6fc;font-size:16px;font-weight:700'>{t["symbol"]}</span>
                      <span style='background:{border};color:#fff;font-size:11px;font-weight:700;
                                   border-radius:4px;padding:2px 7px'>{action_label} {reason_str}</span>
                      <span style='color:#8b949e;font-size:12px'>{t["strategy"]}</span>
                    </div>
                    <div style='color:#8b949e;font-size:13px;margin-top:4px'>
                      qty={t["qty"]}  {price_str}
                    </div>
                  </div>
                  <div style='color:#8b949e;font-size:13px;text-align:right'>{t["time"]}</div>
                </div>
                """, unsafe_allow_html=True)

    _pnl_stream()

    st.divider()

    # ── Today's summary ───────────────────────────────────────────────────────
    st.subheader(f"Today — {datetime.now().strftime('%d %b %Y')}")
    tc1,tc2,tc3,tc4 = st.columns(4)
    try:
        active_names = [v['display'] for v in _cfg.INSTRUMENTS.values() if v.get('active_trade')]
        tc1.metric("Active Instruments", len(active_names))
        tc2.metric("Trading", " + ".join(active_names[:2]))
        tc3.metric("Monitoring", " + ".join([v['display'] for v in _cfg.INSTRUMENTS.values() if not v.get('active_trade')][:2]))
    except Exception:
        tc1.metric("Instruments", "NIFTY + BANKNIFTY")
        tc2.metric("Nifty lot",   "65 Rs/pt")
        tc3.metric("BankNifty lot","30 Rs/pt")
    tc4.metric("Square-off", "15:20 IST")

    # ── Risk limits ───────────────────────────────────────────────────────────
    st.divider()
    st.subheader("Risk Limits")
    try:
        if "config" in sys.modules: del sys.modules["config"]
        import config as cfg
        r1,r2,r3,r4 = st.columns(4)
        r1.metric("Capital",        f"₹{cfg.CAPITAL_INR:,}")
        r2.metric("Max Trades/Day", cfg.MAX_TRADES_PER_DAY)
        r3.metric("Max Daily Loss", f"{cfg.MAX_DAILY_LOSS_PCT}%  (₹{cfg.MAX_DAILY_LOSS_INR:,.0f})")
        r4.metric("Square-off",     cfg.SQUAREOFF_TIME)
    except Exception:
        st.warning("Could not read config.py")

    # ── Live log ──────────────────────────────────────────────────────────────
    with st.expander("📄 Raw Bot Log (last 60 lines)"):
        log_lines = read_today_log()
        st.code("\n".join(log_lines) if log_lines else "No log yet.", language=None)

    st.caption("⚡ P&L and notifications stream every 5 seconds via WebSocket")

# ═══════════════════════════════════════════════════════════════════════════════
#  PAGE 4 — SETTINGS
# ═══════════════════════════════════════════════════════════════════════════════
elif page == "⚙️ Settings":
    st.title("⚙️ Settings")

    try:
        if "config" in sys.modules: del sys.modules["config"]
        import config as cfg
    except Exception as e:
        st.error(f"Cannot load config: {e}"); st.stop()

    st.subheader("Risk Parameters")
    with st.form("risk_form"):
        col1,col2 = st.columns(2)
        capital      = col1.number_input("Capital (₹)", value=cfg.CAPITAL_INR, step=10000)
        max_trades   = col1.number_input("Max Trades / Day", value=cfg.MAX_TRADES_PER_DAY, min_value=1, max_value=10)
        max_open     = col1.number_input("Max Open Positions", value=cfg.MAX_OPEN_TRADES, min_value=1, max_value=5)
        daily_loss   = col2.number_input("Max Daily Loss %", value=cfg.MAX_DAILY_LOSS_PCT, min_value=0.5, max_value=10.0, step=0.5)
        squareoff    = col2.text_input("Square-off Time (HH:MM)", value=cfg.SQUAREOFF_TIME)
        skip_today   = col2.checkbox("Skip Today (news/event day)", value=cfg.SKIP_TODAY)
        save_risk    = st.form_submit_button("💾 Save Risk Settings", type="primary")

    if save_risk:
        cfg_path = BASE / "config.py"
        text = cfg_path.read_text()
        text = text.replace(f"CAPITAL_INR             = {cfg.CAPITAL_INR}", f"CAPITAL_INR             = {capital}")
        text = text.replace(f"MAX_TRADES_PER_DAY      = {cfg.MAX_TRADES_PER_DAY}", f"MAX_TRADES_PER_DAY      = {max_trades}")
        text = text.replace(f"MAX_OPEN_TRADES     = {cfg.MAX_OPEN_TRADES}", f"MAX_OPEN_TRADES     = {max_open}")
        text = text.replace(f'SQUAREOFF_TIME          = "{cfg.SQUAREOFF_TIME}"', f'SQUAREOFF_TIME          = "{squareoff}"')
        text = text.replace(f"SKIP_TODAY              = {cfg.SKIP_TODAY}", f"SKIP_TODAY              = {skip_today}")
        cfg_path.write_text(text)
        st.success("✅ Risk settings saved. Restart bot to apply.")

    st.divider()
    st.subheader("🧪 Paper Trade Mode")

    paper_col, info_col = st.columns([1, 2])
    with paper_col:
        paper_on = st.toggle(
            "Paper Trade (no real orders)",
            value=cfg.PAPER_TRADE,
            key="paper_toggle",
            help="ON = bot runs fully but NO real orders sent to Shoonya. OFF = live trading with real money."
        )
        if st.button("💾 Save Mode", type="primary", use_container_width=True):
            cfg_path = BASE / "config.py"
            text = cfg_path.read_text()
            text = text.replace(f"PAPER_TRADE             = {cfg.PAPER_TRADE}",
                                f"PAPER_TRADE             = {paper_on}")
            cfg_path.write_text(text)
            st.success("✅ Saved. Restart bot to apply.")
            st.rerun()

    with info_col:
        if cfg.PAPER_TRADE:
            st.success("""
            **🧪 PAPER TRADE MODE — Active**
            - All 4 strategies run normally
            - Signals fire at real market prices
            - Positions tracked in memory
            - P&L logged to `logs/paper_YYYYMMDD.csv`
            - **Zero real orders sent to Shoonya**
            - Safe to run without API credentials
            """)
        else:
            st.error("""
            **💸 LIVE TRADING MODE — Active**
            - Real orders placed via Shoonya API
            - Real money at risk
            - Ensure credentials are set and tested
            - Ensure sufficient capital in account
            """)

    # Paper trade log viewer
    paper_log = BASE / "logs" / f"paper_{datetime.now().strftime('%Y%m%d')}.csv"
    if paper_log.exists():
        st.markdown("**Today's Paper Trade Log:**")
        df_paper = pd.read_csv(paper_log)
        if not df_paper.empty:
            total_pnl = df_paper[df_paper['action']=='SELL']['pnl'].sum() if 'pnl' in df_paper.columns else 0
            wins  = len(df_paper[(df_paper['action']=='SELL') & (df_paper.get('pnl', pd.Series([0]*len(df_paper))) > 0)])
            st.dataframe(df_paper, use_container_width=True, hide_index=True)
            st.metric("Paper P&L Today", f"₹{total_pnl:,.0f}")

    st.divider()
    st.subheader("Strategy On/Off")
    sa,sb,sc,sd = st.columns(4)
    sa.toggle("S1 ORB Breakout",   value=True, disabled=True)
    sb.toggle("S2 VWAP Reclaim",   value=True, disabled=True)
    sc.toggle("S3 Range Breakout", value=True, disabled=True)
    sd.toggle("S10 EMA Scalp",     value=True, disabled=True)
    st.caption("All 4 strategies are active. To disable a strategy, set SKIP_TODAY = True above.")

    st.divider()
    st.subheader("🎯 Instrument Auto-Trade Selection")
    st.caption("Toggle which instruments the bot places real orders for. Nifty & BankNifty are ON by default.")

    # Load current active_trade flags from config
    inst_cfg = cfg.INSTRUMENTS
    new_active = {}
    cols = st.columns(len(inst_cfg))
    for idx, (key, icfg) in enumerate(inst_cfg.items()):
        with cols[idx]:
            is_index = key in ("NIFTY", "BANKNIFTY")
            color    = "#1a3a1a" if icfg.get("active_trade", False) else "#3a1a1a"
            badge    = "🟢 DEFAULT" if is_index else "📈 STOCK"
            st.markdown(f"""
            <div style='background:{color};border-radius:10px;padding:12px;text-align:center;margin-bottom:8px'>
              <div style='font-size:11px;color:#8b949e'>{badge}</div>
              <div style='font-size:16px;font-weight:700;color:#f0f6fc'>{icfg['display']}</div>
              <div style='font-size:11px;color:#8b949e'>Lot: {icfg['lot_size']} | Step: {icfg['strike_step']}</div>
            </div>""", unsafe_allow_html=True)
            val = st.toggle(
                "Auto Trade",
                value=icfg.get("active_trade", False),
                key=f"inst_{key}",
                disabled=is_index,
                help="Nifty & BankNifty are always active. Toggle stocks below." if is_index else f"Enable/disable auto-trading for {icfg['display']}"
            )
            new_active[key] = True if is_index else val

    if st.button("💾 Save Instrument Settings", type="primary"):
        cfg_path = BASE / "config.py"
        text = cfg_path.read_text()
        for key, active in new_active.items():
            old = f'"active_trade": {inst_cfg[key].get("active_trade", False)}'
            new = f'"active_trade": {active}'
            # Replace only inside this instrument's block
            text = text.replace(f'        "active_trade": {inst_cfg[key].get("active_trade", False)},', f'        "active_trade": {active},', 1)
        cfg_path.write_text(text)
        st.success("✅ Instrument settings saved. Restart bot to apply.")
        st.rerun()

    st.divider()
    st.subheader("📊 Instrument Details")
    rows = []
    for key, icfg in inst_cfg.items():
        rows.append({
            "Instrument": icfg["display"],
            "Lot Size":   icfg["lot_size"],
            "Strike Step":icfg["strike_step"],
            "Premium":    f"{icfg['premium_pct']*100:.1f}%",
            "ORB Range":  f"{icfg['orb_min']}–{icfg['orb_max']} pts",
            "Auto Trade": "✅ ON" if icfg.get("active_trade") else "❌ OFF",
        })
    st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

    st.divider()
    st.subheader("Backtest Files")
    bf1,bf2 = st.columns(2)
    bf1.info("📄 `backtest_180d.py` — 180-day master backtest (DAYS=185)")
    bf2.info("📄 `backtest_30d.py`  — 30-day backtest (DAYS=35)")

    st.subheader("Danger Zone")
    with st.expander("⚠️ Clear credentials"):
        if st.button("🗑️ Delete saved credentials", type="secondary"):
            CRED_FILE.unlink(missing_ok=True)
            st.success("Credentials deleted.")
            st.rerun()

# ═══════════════════════════════════════════════════════════════════════════════
#  PAGE 5 — OI & PCR (Display Only)
# ═══════════════════════════════════════════════════════════════════════════════
elif page == "📈 OI & PCR":
    st.title("📈 Open Interest & Put-Call Ratio")
    st.caption("📌 Display only — does not affect live strategies. Use as manual confirmation context.")
    st.info("⚠️ Data refreshes every 5 minutes from NSE. Available only during market hours (9:15–15:30 IST).")

    col_r, col_sym = st.columns([1, 3])
    if col_r.button("🔄 Refresh Now", use_container_width=True):
        st.cache_data.clear()
        st.rerun()

    SYMBOLS = {"Nifty 50": "NIFTY", "Bank Nifty": "BANKNIFTY"}

    for display_name, symbol in SYMBOLS.items():
        st.divider()
        st.subheader(f"{'🟦' if symbol=='NIFTY' else '🟧'} {display_name}")

        with st.spinner(f"Fetching {display_name} option chain from NSE..."):
            raw = fetch_option_chain(symbol)

        if raw is None:
            st.error(f"❌ Could not fetch {display_name} data. NSE API may be unavailable outside market hours.")
            continue

        df_oi, spot, expiry = parse_oi(raw)
        if df_oi is None or df_oi.empty:
            st.warning("No data returned."); continue

        m = compute_metrics(df_oi, spot)

        # ── Row 1: Key metrics ────────────────────────────────────────────────
        k1,k2,k3,k4,k5 = st.columns(5)
        k1.metric("Spot Price",    f"{spot:,.2f}")
        k2.metric("Expiry",        expiry[:6] if expiry else "—")
        k3.metric("Max Pain",      f"{m['max_pain']:,}",
                  delta=f"{m['max_pain']-spot:+.0f} pts from spot",
                  delta_color="off")
        k4.metric("CE Wall (Resist)", f"{m['resistance']:,}",
                  delta=f"{m['resistance']-spot:+.0f} pts", delta_color="inverse")
        k5.metric("PE Wall (Support)", f"{m['support']:,}",
                  delta=f"{m['support']-spot:+.0f} pts", delta_color="normal")

        # ── Row 2: PCR gauge + context ────────────────────────────────────────
        pcr_col, ctx_col = st.columns([1, 2])
        pcr = m['pcr']

        with pcr_col:
            st.markdown("**Put-Call Ratio (PCR)**")
            fig_gauge = go.Figure(go.Indicator(
                mode="gauge+number+delta",
                value=pcr,
                delta={'reference': 1.0, 'valueformat': '.2f'},
                number={'valueformat': '.2f', 'font': {'size': 36}},
                gauge={
                    'axis': {'range': [0, 2], 'tickvals': [0, 0.5, 0.7, 1.0, 1.3, 1.5, 2]},
                    'bar': {'color': '#58a6ff'},
                    'steps': [
                        {'range': [0,   0.7], 'color': 'rgba(248,81,73,0.25)'},
                        {'range': [0.7, 1.3], 'color': 'rgba(255,200,0,0.15)'},
                        {'range': [1.3,  2],  'color': 'rgba(63,185,80,0.25)'},
                    ],
                    'threshold': {'line': {'color': 'white', 'width': 2}, 'value': 1.0},
                }
            ))
            fig_gauge.update_layout(height=200, paper_bgcolor='rgba(0,0,0,0)',
                                    margin=dict(l=20,r=20,t=20,b=10),
                                    font=dict(color='white'))
            st.plotly_chart(fig_gauge, use_container_width=True)

        with ctx_col:
            st.markdown("**PCR Interpretation**")
            if pcr < 0.7:
                st.error(f"🔴 PCR {pcr:.2f} — Extreme Call Buying (Greed). Contrarian: bearish bias. Market may reverse DOWN.")
            elif pcr < 0.9:
                st.warning(f"🟡 PCR {pcr:.2f} — Mild bullish sentiment. No strong contrarian signal.")
            elif pcr <= 1.1:
                st.info(f"🔵 PCR {pcr:.2f} — Neutral. Trust price action signals.")
            elif pcr <= 1.3:
                st.warning(f"🟡 PCR {pcr:.2f} — Mild fear/bearishness. Slight contrarian bullish lean.")
            else:
                st.success(f"🟢 PCR {pcr:.2f} — Extreme Put Buying (Fear). Contrarian: bullish bias. Market may reverse UP.")

            st.markdown("**OI Context for Current Signals**")
            gap_resist = m['resistance'] - spot
            gap_support = spot - m['support']
            gap_mp = m['max_pain'] - spot

            if gap_resist < spot * 0.005:
                st.warning(f"⚠️ Resistance wall at {m['resistance']:,} — only {gap_resist:.0f} pts away. Avoid LONG entries near this level.")
            else:
                st.success(f"✅ Resistance wall at {m['resistance']:,} — {gap_resist:.0f} pts clear for LONG trades.")

            if gap_support < spot * 0.005:
                st.warning(f"⚠️ Support wall at {m['support']:,} — only {gap_support:.0f} pts away. Avoid SHORT entries near this level.")
            else:
                st.success(f"✅ Support wall at {m['support']:,} — {gap_support:.0f} pts clear for SHORT trades.")

            st.caption(f"Max Pain {m['max_pain']:,} is {gap_mp:+.0f} pts from spot — price may gravitate here by expiry.")

        # ── Row 3: OI Table ───────────────────────────────────────────────────
        st.markdown("**Option Chain — Top strikes near ATM**")
        near_strikes = df_oi[(df_oi['strike'] >= spot*0.97) & (df_oi['strike'] <= spot*1.03)].copy()
        near_strikes = near_strikes.sort_values('strike', ascending=False)
        near_strikes['CE OI']     = near_strikes['ce_oi'].apply(lambda x: f"{x/100000:.1f}L" if x>=100000 else f"{x:,}")
        near_strikes['CE Chg']    = near_strikes['ce_chg_oi'].apply(lambda x: f"{x:+,.0f}")
        near_strikes['PE OI']     = near_strikes['pe_oi'].apply(lambda x: f"{x/100000:.1f}L" if x>=100000 else f"{x:,}")
        near_strikes['PE Chg']    = near_strikes['pe_chg_oi'].apply(lambda x: f"{x:+,.0f}")
        near_strikes['PCR']       = (near_strikes['pe_oi'] / near_strikes['ce_oi'].replace(0,1)).round(2)
        near_strikes['ATM']       = near_strikes['strike'].apply(lambda s: '← ATM' if abs(s-spot)<(50 if symbol=='NIFTY' else 100) else '')
        display_cols = ['strike','CE OI','CE Chg','ce_ltp','PE OI','PE Chg','pe_ltp','PCR','ATM']
        disp = near_strikes[display_cols].rename(columns={'strike':'Strike','ce_ltp':'CE LTP','pe_ltp':'PE LTP'})

        def highlight_atm(row):
            if '← ATM' in str(row.get('ATM','')):
                return ['background-color:rgba(88,166,255,0.15)']*len(row)
            return ['']*len(row)

        st.dataframe(disp.style.apply(highlight_atm, axis=1),
                     use_container_width=True, hide_index=True, height=300)

        # ── Row 4: OI Bar Chart ───────────────────────────────────────────────
        st.markdown("**CE vs PE Open Interest by Strike**")
        chart_df = df_oi[(df_oi['strike'] >= spot*0.95) & (df_oi['strike'] <= spot*1.05)].copy()
        chart_df['strike_str'] = chart_df['strike'].astype(str)
        fig_oi = go.Figure()
        fig_oi.add_trace(go.Bar(
            x=chart_df['strike_str'], y=chart_df['ce_oi'],
            name='Call OI', marker_color='rgba(248,81,73,0.75)',
            hovertemplate='Strike:%{x}<br>CE OI:%{y:,}<extra></extra>'))
        fig_oi.add_trace(go.Bar(
            x=chart_df['strike_str'], y=chart_df['pe_oi'],
            name='Put OI', marker_color='rgba(63,185,80,0.75)',
            hovertemplate='Strike:%{x}<br>PE OI:%{y:,}<extra></extra>'))
        fig_oi.add_vline(x=str(round(spot/50)*50 if symbol=='NIFTY' else round(spot/100)*100),
                         line_color='white', line_dash='dot', line_width=1,
                         annotation_text=f'Spot {spot:.0f}', annotation_font_color='white')
        fig_oi.update_layout(
            barmode='group', height=320,
            paper_bgcolor='rgba(0,0,0,0)', plot_bgcolor='rgba(0,0,0,0)',
            yaxis=dict(gridcolor='rgba(255,255,255,0.08)', title='Open Interest'),
            xaxis=dict(gridcolor='rgba(255,255,255,0.08)', title='Strike'),
            legend=dict(orientation='h', y=-0.25),
            margin=dict(l=10,r=10,t=10,b=10))
        st.plotly_chart(fig_oi, use_container_width=True)

    st.divider()
    st.markdown("""
    **How to use OI & PCR manually with OptionKing signals:**
    | Signal | Check before entering |
    |---|---|
    | S1 LONG fires | Is entry price near CE wall? If yes, be cautious |
    | S1 SHORT fires | Is entry price near PE wall? If yes, be cautious |
    | PCR < 0.7 | Avoid new LONG entries — extreme greed, reversal risk |
    | PCR > 1.3 | Avoid new SHORT entries — extreme fear, bounce likely |
    | Max Pain above spot | Slight bullish pull expected by expiry |
    | Max Pain below spot | Slight bearish pull expected by expiry |
    """)
    st.caption("🔒 OI/PCR does NOT automatically block any trades. All strategy decisions remain unchanged.")
