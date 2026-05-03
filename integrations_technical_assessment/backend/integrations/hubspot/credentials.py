"""HubSpot credentials access — Stage 3 (auto refresh under a Redis lock).

Credentials are persistent (24h TTL — outlives the access-token expiry so
refresh can run). Every read checks `expires_at_epoch`; if the access token
is within REFRESH_BUFFER_SECONDS of expiry, the read transparently refreshes
the token via HubSpot's refresh endpoint.

Concurrent callers (e.g. 50 workflow nodes invoking the MCP surface at once)
serialize on a Redis SETNX lock so HubSpot sees one refresh request, not 50.
The first caller refreshes; the rest wait, then re-read the new token from
Redis.

This module still uses sync `requests` for refresh. Commit 8 migrates the
HTTP layer to async httpx + retry + Retry-After.
"""

import time
from typing import Any

import httpx
from fastapi import HTTPException

from config import require_hubspot_credentials
from integrations._http import APIError, request as http_request
from integrations._security import decrypt_credentials, encrypt_credentials
from integrations.hubspot._constants import (
    CREDENTIALS_TTL_SECONDS,
    REFRESH_BUFFER_SECONDS,
    TOKEN_URL,
)
from integrations.hubspot._keys import credentials_key
from redis_client import (
    add_key_value_redis,
    get_value_redis,
    redis_lock,
)


def _refresh_lock_key(org_id: str, user_id: str) -> str:
    return f"hubspot_refresh_lock:{org_id}:{user_id}"


def _is_expiring(creds: dict[str, Any]) -> bool:
    return creds.get("expires_at_epoch", 0) - time.time() < REFRESH_BUFFER_SECONDS


def _public_view(creds: dict[str, Any]) -> dict[str, Any]:
    """Strip server-only fields before handing creds to the frontend."""
    return {
        "access_token": creds.get("access_token"),
        "expires_at_epoch": creds.get("expires_at_epoch"),
        "hub_id": creds.get("hub_id"),
        "scopes": creds.get("scopes", []),
    }


async def _read_decrypted(org_id: str, user_id: str) -> dict[str, Any] | None:
    raw = await get_value_redis(credentials_key(org_id, user_id))
    if not raw:
        return None
    raw_text = raw.decode() if isinstance(raw, (bytes, bytearray)) else raw
    return decrypt_credentials(raw_text)


async def _refresh(user_id: str, org_id: str, creds: dict[str, Any]) -> dict[str, Any]:
    """Refresh the access token under a distributed lock so concurrent callers
    don't all hit HubSpot. The first caller refreshes; the rest wait for the
    lock, re-read the new credentials from Redis, and skip the network call."""
    refresh_token = creds.get("refresh_token")
    if not refresh_token:
        raise HTTPException(
            status_code=400,
            detail="HubSpot credentials lack refresh_token — re-authorize required.",
        )

    async with redis_lock(_refresh_lock_key(org_id, user_id), timeout=30):
        # Re-read inside the lock — another worker may have just refreshed.
        current = await _read_decrypted(org_id, user_id)
        if current and not _is_expiring(current):
            return current

        client_id, client_secret = require_hubspot_credentials()
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                response = await http_request(
                    client,
                    "POST",
                    TOKEN_URL,
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                    data={
                        "grant_type": "refresh_token",
                        "client_id": client_id,
                        "client_secret": client_secret,
                        "refresh_token": refresh_token,
                    },
                )
        except APIError as exc:
            raise HTTPException(
                status_code=400,
                detail=f"HubSpot refresh failed: {exc.body}",
            ) from exc

        new = response.json()
        # Refresh response sometimes omits refresh_token — keep the prior one.
        new.setdefault("refresh_token", refresh_token)
        new["expires_at_epoch"] = int(time.time()) + int(new.get("expires_in", 1800))
        # Carry over hub_id from the prior credentials.
        new.setdefault("hub_id", creds.get("hub_id"))
        new.setdefault("scopes", creds.get("scopes", []))

        await add_key_value_redis(
            credentials_key(org_id, user_id),
            encrypt_credentials(new),
            expire=CREDENTIALS_TTL_SECONDS,
        )
        return new


async def get_hubspot_credentials(user_id: str, org_id: str) -> dict[str, Any]:
    """Read credentials, refresh if expiring, return the public (browser-safe)
    view. Refresh token never leaves the server."""
    creds = await _read_decrypted(org_id, user_id)
    if not creds:
        raise HTTPException(status_code=400, detail="No credentials found.")

    if _is_expiring(creds):
        creds = await _refresh(user_id, org_id, creds)

    return _public_view(creds)


async def get_hubspot_credentials_internal(user_id: str, org_id: str) -> dict[str, Any]:
    """Same as `get_hubspot_credentials` but returns the full creds dict
    (refresh_token, hub_id, all scopes) for internal callers — MCP tool
    invocations, /load, /health."""
    creds = await _read_decrypted(org_id, user_id)
    if not creds:
        raise HTTPException(status_code=400, detail="No credentials found.")
    if _is_expiring(creds):
        creds = await _refresh(user_id, org_id, creds)
    return creds
