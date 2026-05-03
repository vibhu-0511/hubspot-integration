"""Per-connection health view — operational telemetry.

The kind of payload an SRE / integrations engineer wants when triaging a
broken connection: token expiry, scopes, hub_id, sample item counts.
Returns connected:false rather than 4xx when no creds exist so the frontend
can render a "Not connected yet" panel without special-casing error
responses.
"""

import time
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

from integrations._http import APIError, request as http_request
from integrations._security import decrypt_credentials
from integrations.hubspot._constants import API_BASE, REFRESH_BUFFER_SECONDS
from integrations.hubspot._keys import credentials_key
from integrations.hubspot.items import _OBJECT_SPECS
from redis_client import get_value_redis


async def get_hubspot_health(user_id: str, org_id: str) -> dict:
    raw = await get_value_redis(credentials_key(org_id, user_id))
    if not raw:
        return {"connected": False, "provider": "hubspot"}

    raw_text = raw.decode() if isinstance(raw, (bytes, bytearray)) else raw
    creds = decrypt_credentials(raw_text)

    expires_in = max(0, int(creds.get("expires_at_epoch", 0) - time.time()))
    needs_refresh = expires_in < REFRESH_BUFFER_SECONDS

    items_by_type: dict[str, int] = {}
    last_error: Optional[str] = None

    # Cheap probe: fetch limit=1 per type just to confirm credentials work
    # and the right scopes are present. Production would read precomputed
    # counts from a sync-results table instead.
    try:
        async with httpx.AsyncClient(
            headers={"Authorization": f"Bearer {creds.get('access_token')}"},
            timeout=10,
        ) as client:
            for spec in _OBJECT_SPECS:
                try:
                    resp = await http_request(
                        client,
                        "GET",
                        f"{API_BASE}{spec['path']}",
                        params={"limit": 1, "properties": "createdate"},
                    )
                    items_by_type[spec["type"].lower()] = len(
                        resp.json().get("results", [])
                    )
                except APIError as exc:
                    items_by_type[spec["type"].lower()] = 0
                    last_error = f"{spec['type']}: {exc.status}"
    except Exception as exc:
        last_error = str(exc)

    return {
        "connected": True,
        "provider": "hubspot",
        "hub_id": creds.get("hub_id"),
        "scopes": creds.get("scopes", []),
        "user_email": creds.get("user_email"),
        "token_expires_in_seconds": expires_in,
        "needs_refresh": needs_refresh,
        "items_count_sample": sum(items_by_type.values()),
        "items_by_type_sample": items_by_type,
        "last_error": last_error,
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }
