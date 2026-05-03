"""HubSpot OAuth handshake — Stage 3 (async httpx + token introspection).

Replaces sync `requests` with the shared async retry/Retry-After client in
integrations/_http.py. Also calls /oauth/v1/access-tokens/{token} on
exchange to capture hub_id, scopes, and the user's email — surfaced by
/health and used to build deep-link URLs in items.py.

postMessage handoff in the callback HTML lands in commit 9; the close-only
script stays here for now.
"""

import time
from typing import Any
from urllib.parse import urlencode

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse

from config import require_hubspot_credentials, settings
from integrations._http import APIError, request as http_request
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
    TOKEN_INFO_URL,
    TOKEN_URL,
)
from integrations.hubspot._keys import credentials_key, state_replay_key
from redis_client import (
    add_key_value_redis,
    redis_client,
    set_if_not_exists,
)


async def authorize_hubspot(user_id: str, org_id: str) -> str:
    require_hubspot_credentials()

    sid = new_state_id()
    state_token = sign_state({
        "user_id": user_id,
        "org_id": org_id,
        "sid": sid,
    })
    await set_if_not_exists(state_replay_key(sid), "1", expire=STATE_TTL_SECONDS)

    params = {
        "client_id": settings.hubspot_client_id,
        "redirect_uri": settings.hubspot_redirect_uri,
        "scope": settings.hubspot_scopes,
        "state": state_token,
    }
    return f"{AUTHORIZE_URL}?{urlencode(params)}"


async def _enrich(token_payload: dict[str, Any]) -> dict[str, Any]:
    """Add expires_at_epoch (absolute) and look up hub_id via introspection."""
    creds = dict(token_payload)
    creds["expires_at_epoch"] = int(time.time()) + int(token_payload.get("expires_in", 1800))

    access = token_payload.get("access_token")
    if access:
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                resp = await http_request(client, "GET", f"{TOKEN_INFO_URL}/{access}")
                info = resp.json()
                creds["hub_id"] = info.get("hub_id")
                creds["scopes"] = info.get("scopes", [])
                creds["user_email"] = info.get("user")
        except Exception:
            # Introspection is non-critical — main flow still works without it.
            pass

    return creds


async def oauth2callback_hubspot(request: Request):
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

    deleted = await redis_client.delete(state_replay_key(sid))
    if not deleted:
        raise HTTPException(
            status_code=400, detail="State already redeemed or expired"
        )

    client_id, client_secret = require_hubspot_credentials()

    try:
        async with httpx.AsyncClient(timeout=10) as client:
            token_resp = await http_request(
                client,
                "POST",
                TOKEN_URL,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                data={
                    "grant_type": "authorization_code",
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "redirect_uri": settings.hubspot_redirect_uri,
                    "code": code,
                },
            )
    except APIError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"HubSpot rejected token exchange: {exc.body}",
        ) from exc

    creds = await _enrich(token_resp.json())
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
