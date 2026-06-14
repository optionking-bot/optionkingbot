"""
Shoonya OAuth token generator.

Usage:
  1. Fill Secret_Code in cred.yml (from trade.shoonya.com > Profile > API)
  2. Run: python test_oauth.py
  3. Browser opens — log in to Shoonya
  4. After redirect, paste the full URL here
  5. access_token is saved to cred.yml automatically
"""

import hashlib
import json
import webbrowser
import urllib.parse
import requests
import yaml
from pathlib import Path

CRED_FILE = Path(__file__).parent / "cred.yml"
API_BASE  = "https://api.shoonya.com/NorenWClientTP"


def load_creds():
    with open(CRED_FILE) as f:
        return yaml.safe_load(f)


def save_token(token: str):
    text = CRED_FILE.read_text()
    lines = []
    for line in text.splitlines():
        if line.startswith("Access_token:"):
            lines.append(f"Access_token: {token}")
        else:
            lines.append(line)
    CRED_FILE.write_text("\n".join(lines) + "\n")
    print(f"\nSaved access_token to {CRED_FILE}")


def main():
    creds = load_creds()

    client_id   = creds["client_id"]
    secret_code = creds["Secret_Code"]
    oauth_url   = creds["oauth_url"]

    if "YOUR_SECRET_CODE_HERE" in secret_code:
        print("ERROR: Fill in Secret_Code in cred.yml first.")
        print("  Get it from: trade.shoonya.com > Profile > API")
        return

    # Step 1: open browser for user to log in
    login_url = f"{oauth_url}?client_id={client_id}&redirect_uri=https://trade.shoonya.com&response_type=code"
    print(f"\nOpening browser:\n  {login_url}\n")
    webbrowser.open(login_url)

    # Step 2: get the redirect URL from user
    print("After login you will be redirected to a URL like:")
    print("  https://trade.shoonya.com/?code=XXXXXXXX-XXXX-...\n")
    redirect = input("Paste the full redirect URL here: ").strip()

    parsed = urllib.parse.urlparse(redirect)
    params = urllib.parse.parse_qs(parsed.query)
    if "code" not in params:
        print("ERROR: No 'code' found in the URL. Did you paste the full redirect URL?")
        return
    code = params["code"][0]
    print(f"\nExtracted code: {code}")

    # Step 3: compute checksum = SHA256(api_key + secret_key + code)
    raw        = client_id + secret_code + code
    checksum   = hashlib.sha256(raw.encode()).hexdigest()
    print(f"Checksum: {checksum}")

    # Step 4: call GenAcsTok
    payload = json.dumps({"code": code, "checksum": checksum})
    resp = requests.post(
        f"{API_BASE}/GenAcsTok",
        data=f"jData={payload}",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=15,
    )
    data = resp.json()

    if data.get("stat") != "Ok":
        print(f"\nERROR from API: {data}")
        return

    token = data["access_token"]
    print(f"\nSUCCESS! access_token: {token[:20]}...")
    save_token(token)

    print("\nYou can now use this token in your bot.")
    print("Add to your environment or update auth.py to use OAuth flow.")


if __name__ == "__main__":
    main()
