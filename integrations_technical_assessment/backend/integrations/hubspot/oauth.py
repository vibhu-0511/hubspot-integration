"""HubSpot OAuth handshake — Stage 1.

This is the Notion/Airtable-shaped version of the flow:
  * State is a JSON blob with a random nonce + (user_id, org_id), stored
    in Redis under hubspot_state:{org_id}:{user_id} so the callback can
    verify the nonce.
  * Credentials are stored plaintext.
  * HTTP calls use sync `requests`.

Later commits replace each piece:
  commit 5  HMAC-signed state + Redis replay guard
  commit 6  Fernet token vault
  commit 7  auto refresh under a Redis distributed lock
  commit 8  async httpx with retry + Retry-After
  commit 9  postMessage handoff in the callback HTML

This file is intentionally close to `notion.py` so the diff at each later
commit is reviewable in isolation.
"""

import json
import os
import secrets
from urllib.parse import urlencode

import requests
from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse

from integrations.hubspot._constants import (
    AUTHORIZE_URL,
    CREDENTIALS_TTL_SECONDS,
    DEFAULT_SCOPES,
    STATE_TTL_SECONDS,
    TOKEN_URL,
)
from integrations.hubspot._keys import credentials_key, state_key
from redis_client import (
    add_key_value_redis,
    delete_key_redis,
    get_value_redis,
)

CLIENT_ID = os.environ.get("HUBSPOT_CLIENT_ID", "")
CLIENT_SECRET = os.environ.get("HUBSPOT_CLIENT_SECRET", "")
REDIRECT_URI = os.environ.get(
    "HUBSPOT_REDIRECT_URI",
    "http://localhost:8000/integrations/hubspot/oauth2callback",
)
SCOPES = os.environ.get("HUBSPOT_SCOPES", DEFAULT_SCOPES)


async def authorize_hubspot(user_id: str, org_id: str) -> str:
    """Build the HubSpot authorize URL and stash a verifiable state in Redis.

    The state we send out on the wire is the entire JSON blob — the callback
    decodes it, then cross-checks the nonce against the Redis copy."""
    state_data = {
        "state": secrets.token_urlsafe(32),
        "user_id": user_id,
        "org_id": org_id,
    }
    encoded_state = json.dumps(state_data)
    await add_key_value_redis(
        state_key(org_id, user_id),
        encoded_state,
        expire=STATE_TTL_SECONDS,
    )

    params = {
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "scope": SCOPES,
        "state": encoded_state,
    }
    return f"{AUTHORIZE_URL}?{urlencode(params)}"


async def oauth2callback_hubspot(request: Request):
    """Verify state, exchange code for tokens, store credentials, close popup."""
    if request.query_params.get("error"):
        raise HTTPException(
            status_code=400,
            detail=request.query_params.get("error_description")
            or request.query_params.get("error"),
        )

    code = request.query_params.get("code")
    encoded_state = request.query_params.get("state")
    if not code or not encoded_state:
        raise HTTPException(status_code=400, detail="Missing code or state")

    try:
        state_data = json.loads(encoded_state)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="Malformed state") from exc

    nonce = state_data.get("state")
    user_id = state_data.get("user_id")
    org_id = state_data.get("org_id")
    if not (nonce and user_id and org_id):
        raise HTTPException(status_code=400, detail="Incomplete state payload")

    saved = await get_value_redis(state_key(org_id, user_id))
    if not saved:
        raise HTTPException(status_code=400, detail="State expired or unknown")
    saved_text = saved.decode() if isinstance(saved, (bytes, bytearray)) else saved
    if json.loads(saved_text).get("state") != nonce:
        raise HTTPException(status_code=400, detail="State does not match")

    # HubSpot's token endpoint takes form-encoded client_id + client_secret in
    # the body (no PKCE, no Basic auth — different from Airtable).
    response = requests.post(
        TOKEN_URL,
        data={
            "grant_type": "authorization_code",
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
            "redirect_uri": REDIRECT_URI,
            "code": code,
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=10,
    )
    if response.status_code != 200:
        raise HTTPException(
            status_code=400,
            detail=f"HubSpot rejected token exchange: {response.text}",
        )

    creds = response.json()
    await add_key_value_redis(
        credentials_key(org_id, user_id),
        json.dumps(creds),
        expire=CREDENTIALS_TTL_SECONDS,
    )
    await delete_key_redis(state_key(org_id, user_id))

    close_window_script = """
    <html>
        <script>
            window.close();
        </script>
    </html>
    """
    return HTMLResponse(content=close_window_script)
