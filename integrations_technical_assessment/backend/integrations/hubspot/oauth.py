"""HubSpot OAuth handshake — Stage 2 (HMAC state + replay guard).

Replaces the JSON-blob state pattern from commit 1 with:
  * An HMAC-signed state token that the callback verifies statelessly.
  * A single-use Redis replay-guard key — the callback atomically deletes
    it; a second redemption returns 0 from DEL and is rejected.

Credentials are still plaintext at this commit. Fernet encryption arrives
in commit 6, async httpx in commit 8, postMessage handoff in commit 9.
"""

import json
import time
from urllib.parse import urlencode

import requests
from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse

from config import require_hubspot_credentials, settings
from integrations._security import (
    encrypt_credentials,
    new_state_id,
    sign_state,
    verify_state,
)
from integrations.hubspot._constants import (
    AUTHORIZE_URL,
    CREDENTIALS_TTL_SECONDS,
    STATE_TTL_SECONDS,
    TOKEN_URL,
)
from integrations.hubspot._keys import credentials_key, state_replay_key
from redis_client import (
    add_key_value_redis,
    redis_client,
    set_if_not_exists,
)


async def authorize_hubspot(user_id: str, org_id: str) -> str:
    """Build a HubSpot authorize URL with an HMAC-signed state token.

    The state contains user_id, org_id, and a random sid. A SETNX key on
    `hubspot_state_replay:{sid}` enforces single use — the callback
    atomically deletes it as part of redemption."""
    require_hubspot_credentials()

    sid = new_state_id()
    state_token = sign_state({
        "user_id": user_id,
        "org_id": org_id,
        "sid": sid,
    })

    # Replay guard. The state token alone is replayable until iat+max_age;
    # the SETNX key makes it strictly single-use.
    await set_if_not_exists(state_replay_key(sid), "1", expire=STATE_TTL_SECONDS)

    params = {
        "client_id": settings.hubspot_client_id,
        "redirect_uri": settings.hubspot_redirect_uri,
        "scope": settings.hubspot_scopes,
        "state": state_token,
    }
    return f"{AUTHORIZE_URL}?{urlencode(params)}"


async def oauth2callback_hubspot(request: Request):
    """Verify state, atomically consume the replay guard, exchange code for
    tokens, store credentials, close the popup."""
    if request.query_params.get("error"):
        raise HTTPException(
            status_code=400,
            detail=request.query_params.get("error_description")
            or request.query_params.get("error"),
        )

    code = request.query_params.get("code")
    state_token = request.query_params.get("state")
    if not code or not state_token:
        raise HTTPException(status_code=400, detail="Missing code or state")

    try:
        state_payload = verify_state(state_token)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid state: {exc}") from exc

    user_id = state_payload["user_id"]
    org_id = state_payload["org_id"]
    sid = state_payload["sid"]

    # DEL returns the count deleted. 0 means the replay guard was already
    # gone — either redeemed or expired. Reject in either case.
    deleted = await redis_client.delete(state_replay_key(sid))
    if not deleted:
        raise HTTPException(
            status_code=400, detail="State already redeemed or expired"
        )

    client_id, client_secret = require_hubspot_credentials()

    response = requests.post(
        TOKEN_URL,
        data={
            "grant_type": "authorization_code",
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": settings.hubspot_redirect_uri,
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
    creds["expires_at_epoch"] = int(time.time()) + int(creds.get("expires_in", 1800))
    # Encrypt before write — Redis only ever sees ciphertext.
    await add_key_value_redis(
        credentials_key(org_id, user_id),
        encrypt_credentials(creds),
        expire=CREDENTIALS_TTL_SECONDS,
    )

    close_window_script = """
    <html>
        <script>
            window.close();
        </script>
    </html>
    """
    return HTMLResponse(content=close_window_script)
