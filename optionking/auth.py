import logging
import sys
from pathlib import Path

import yaml
from NorenRestApiPy.NorenApi import NorenApi

import config

logger = logging.getLogger("optionking.auth")

_OAUTH_DIR  = Path(__file__).parent / "shoonya_oauth"
_CRED_FILE  = _OAUTH_DIR / "cred.yml"


class ShoonyaSession(NorenApi):
    def __init__(self):
        super().__init__(
            host="https://api.shoonya.com/NorenWClientAPI/",
            websocket="wss://api.shoonya.com/NorenWSAPI/",
        )

    def on_order_update(self, message):
        logger.info("Order update: %s", message)


_session: ShoonyaSession | None = None


def get_session() -> ShoonyaSession:
    global _session
    if _session is None:
        _session = _login()
    return _session


# ── Internal helpers ──────────────────────────────────────────────────────────

def _load_creds() -> dict:
    with open(_CRED_FILE) as f:
        return yaml.safe_load(f) or {}


def _save_creds(creds: dict):
    with open(_CRED_FILE, "w") as f:
        yaml.dump(creds, f)


def _get_access_token() -> str:
    creds = _load_creds()
    token = str(creds.get("Access_token", "")).strip()
    if token and token not in ("#it will be auto picked", ""):
        logger.info("Using stored OAuth access token")
        return token
    return _refresh_token(creds)


def _refresh_token(creds: dict) -> str:
    """Auto-login via headless Chrome, exchange auth code for access token."""
    logger.info("No valid token — running automated OAuth login...")
    sys.path.insert(0, str(_OAUTH_DIR))
    from get_auth_code import get_auth_code

    auth_code = get_auth_code()
    logger.info("Auth code captured, exchanging for access token...")

    api = ShoonyaSession()
    try:
        result = api.getAccessToken(
            auth_code,
            creds["Secret_Code"],
            creds["client_id"],
            creds["UID"],
        )
    except Exception as e:
        raise RuntimeError(f"getAccessToken failed: {e}") from e

    if result is None:
        import requests as _req
        current_ip = _req.get("https://api.ipify.org", timeout=5).text.strip()
        raise RuntimeError(
            f"getAccessToken returned None (INVALID_IP likely).\n"
            f"  Current machine IP : {current_ip}\n"
            f"  Registered API IP  : 106.216.237.101\n"
            f"  Fix: Update the IP in Shoonya developer portal → API key FN221320_U"
        )

    access_token, uid, refresh_token, actid = result
    creds["Access_token"] = access_token
    creds["Account_ID"]   = actid
    _save_creds(creds)
    logger.info("OAuth token saved for account %s", actid)
    return access_token


def _login() -> ShoonyaSession:
    access_token = _get_access_token()
    api = ShoonyaSession()
    # injectOAuthHeader(token, UID, AID) — library v0.0.38 signature
    api.injectOAuthHeader(access_token, config.SHOONYA_USER_ID, config.SHOONYA_USER_ID)
    logger.info("Authenticated via OAuth as %s", config.SHOONYA_USER_ID)
    return api


def invalidate_session():
    """Call this if you get 'Session Expired' errors to force re-login."""
    global _session
    creds = _load_creds()
    creds["Access_token"] = ""
    _save_creds(creds)
    _session = None
    logger.info("Session invalidated — will re-authenticate on next call")
