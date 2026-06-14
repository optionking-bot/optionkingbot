# OptionKing — NSE Options Trading Bot

Automated options trading bot for Nifty 50 and BankNifty on NSE/NFO via Shoonya (Finvasia) broker.

---

## Credentials You Need

Before starting, collect these from your Shoonya account:

| Field | Where to find it |
|---|---|
| User ID | Your Shoonya login ID (e.g. FN221320) |
| Password | Your Shoonya login password |
| TOTP Secret | Shoonya app → Profile → API → Enable API → copy the secret key |
| API Key | Shoonya developer portal → API Key field |
| Vendor Code | Shoonya developer portal → Vendor Code (usually `USERID_U`) |
| IMEI | Any string, e.g. `abc1234` |
| client_id | Same as Vendor Code (e.g. `FN221320_U`) |
| secret_code | Shoonya developer portal → Secret / OAuth Secret |

---

## Step 1 — Install Python Dependencies

```bash
cd /Users/pur82536/SHARE-MAHARAJA/optionking
pip install -r requirements.txt --break-system-packages
pip install -r shoonya_oauth/requirements.txt --break-system-packages
```

Required packages installed:
- `NorenRestApiPy` / `NorenRestApiOAuth` — Shoonya API client
- `selenium`, `webdriver-manager` — headless browser for OAuth login
- `pyotp` — TOTP two-factor authentication
- `pandas`, `numpy` — data processing

---

## Step 2 — Install Google Chrome

The bot uses headless Chrome for the OAuth login flow. Chrome must be installed.

```bash
# Check if Chrome is installed
/Applications/Google\ Chrome.app/Contents/MacOS/Google\ Chrome --version
```

If not installed, download from: https://www.google.com/chrome/

---

## Step 3 — Fill in Your Credentials

**File: `config.py`** — edit these 5 lines:

```python
SHOONYA_USER_ID     = "FN221320"
SHOONYA_PASSWORD    = "YourPassword"
SHOONYA_TOTP_SECRET = "YOURTOTP32CHARSECRET"
SHOONYA_VENDOR_CODE = "FN221320_U"
SHOONYA_API_SECRET  = "your_api_key_here"
```

**File: `shoonya_oauth/cred.yml`** — fill in your OAuth credentials:

```yaml
Access_token: ''
Account_ID: FN221320
Secret_Code: your_oauth_secret_code_here
UID: FN221320
client_id: FN221320_U
oauth_url: https://api.shoonya.com/NorenWeb/authorize/oauth
```

Leave `Access_token: ''` — the bot fills it in automatically on first login.

---

## Step 4 — Whitelist Your IP in Shoonya Developer Portal

The Shoonya API only accepts requests from a registered IP address.

1. Open https://shoonya.finvasia.com → log in
2. Go to **API / Developer** section
3. Find your API key (Vendor Code `FN221320_U`)
4. Set the **IP Address** field to your current machine's public IP

To find your current IP:
```bash
curl https://api.ipify.org
```

> **Note:** Jio and most home ISPs assign dynamic IPs. If the IP changes, you must update it in the portal again and force a re-login (Step 6).

---

## Step 5 — First Login (Get OAuth Access Token)

Run this once to authenticate and save the access token:

```bash
cd /Users/pur82536/SHARE-MAHARAJA/optionking
python3 -c "
import logging
logging.basicConfig(level=logging.INFO)
import auth
auth.invalidate_session()
s = auth.get_session()
print('Connected successfully!')
"
```

What happens:
1. Headless Chrome opens the Shoonya OAuth login page
2. Bot fills in your User ID, Password, and TOTP automatically
3. Auth code is captured from the browser redirect
4. Access token is fetched from Shoonya API
5. Token is saved to `shoonya_oauth/cred.yml`

On success you will see:
```
INFO Auth code captured, exchanging for access token...
INFO OAuth token saved for account FN221320
INFO Authenticated via OAuth as FN221320
Connected successfully!
```

---

## Step 6 — Verify API Connection

Run this to confirm all endpoints work:

```bash
cd /Users/pur82536/SHARE-MAHARAJA/optionking
python3 -c "
import auth
s = auth.get_session()

q = s.get_quotes('NSE', '26000')
print('Nifty 50 LTP:', q.get('lp') if q else 'FAILED')

q2 = s.get_quotes('NSE', '26009')
print('BankNifty LTP:', q2.get('lp') if q2 else 'FAILED')

lim = s.get_limits()
print('Account funds: payin =', lim.get('payin') if lim else 'FAILED')

pos = s.get_positions()
print('Positions:', 'None open' if pos is None else len(pos))
"
```

Expected output:
```
Nifty 50 LTP: 23242.10
BankNifty LTP: 55194.50
Account funds: payin = 64000.00
Positions: None open
```

---

## Step 7 — Configure Bot Settings

Open `config.py` and review:

```python
# Paper trade mode — True = no real orders, False = live trading
PAPER_TRADE = True

# Capital and risk
CAPITAL_INR          = 100000
MAX_DAILY_LOSS_PCT   = 3.0       # stop trading if loss > 3% of capital
MAX_TRADES_PER_DAY   = 2

# Instruments (set active_trade: True/False per instrument)
# NIFTY and BANKNIFTY are ON by default
# AXISBANK, SUNPHARMA, HDFCBANK are OFF
```

Start with `PAPER_TRADE = True` to test signals without placing real orders.

---

## Step 8 — Run the Bot

```bash
cd /Users/pur82536/SHARE-MAHARAJA/optionking
python3 main.py
```

The bot runs from **09:15 to 15:20 IST**. All open positions are force-squared off at 15:20.

---

## Step 9 — Switch to Live Trading

When you are confident after paper trading:

1. Open `config.py`
2. Change `PAPER_TRADE = True` → `PAPER_TRADE = False`
3. Restart the bot

```bash
python3 main.py
```

---

## File Structure

| File | Purpose |
|---|---|
| `config.py` | All settings — credentials, risk limits, strategy params |
| `auth.py` | OAuth login, token storage, session management |
| `main.py` | Main bot loop — starts all strategies |
| `market_data.py` | Fetch index LTP, option chain, candles |
| `signal_engine.py` | Entry signal logic for all strategies |
| `order_manager.py` | Place / modify / cancel orders |
| `risk_manager.py` | Stop-loss, target, daily loss limit, square-off |
| `candle_store.py` | Intraday candle builder from tick data |
| `indicators.py` | EMA, VWAP, RSI calculation |
| `shoonya_oauth/cred.yml` | OAuth credentials and saved access token |
| `shoonya_oauth/get_auth_code.py` | Headless Chrome Selenium OAuth flow |

---

## Strategies

| Strategy | Trigger | Instruments |
|---|---|---|
| S1 — ORB 15-min | Breakout of first 15-min opening range | Nifty, BankNifty |
| S2 — VWAP Reclaim | Price reclaims VWAP after 4+ candles away | Nifty, BankNifty |
| S3 — First Hour Breakout | Breakout of consolidation after 1H range | Nifty, BankNifty |
| S10 — EMA Scalp | 9/21 EMA crossover with RSI + VWAP filter | Nifty, BankNifty |

---

## Troubleshooting

### "INVALID_IP" error on login

Your machine's IP changed. Fix:
```bash
# 1. Find your new IP
curl https://api.ipify.org

# 2. Go to Shoonya developer portal → update IP to the above value

# 3. Force re-login
python3 -c "import auth; auth.invalidate_session(); auth.get_session(); print('OK')"
```

### "Session Expired" error during trading

The access token expired (valid ~24 hours). Fix:
```bash
python3 -c "import auth; auth.invalidate_session(); auth.get_session(); print('OK')"
```

### Selenium timed out / Chrome not found

Make sure Chrome is installed and up to date:
```bash
/Applications/Google\ Chrome.app/Contents/MacOS/Google\ Chrome --version
```

### Bot places no orders

Check `config.py`:
- `SKIP_TODAY` should be `False`
- `PAPER_TRADE` should be `False` for live orders
- `active_trade: True` for the instruments you want

---

## Risk Controls (Always Active)

- Maximum `MAX_TRADES_PER_DAY = 2` trades per day
- Stop-loss built into every strategy (S1: 30%, S2: 25%, S10: 15%)
- Bot stops all new entries if daily loss exceeds `MAX_DAILY_LOSS_INR`
- Hard square-off of all positions at `15:20 IST` every day
- `MAX_OPEN_TRADES = 2` positions maximum at any time
