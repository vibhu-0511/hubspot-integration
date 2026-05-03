"""HubSpot credentials access — Stage 1.

Plaintext read-and-delete from Redis, matching the Notion/Airtable reference
flow. Real production use cases (MCP tool calls, /load, /health) need
repeated access without re-auth — that arrives in commit 7 along with
auto-refresh under a Redis distributed lock.
"""

import json

from fastapi import HTTPException

from integrations.hubspot._keys import credentials_key
from redis_client import delete_key_redis, get_value_redis


async def get_hubspot_credentials(user_id: str, org_id: str) -> dict:
    raw = await get_value_redis(credentials_key(org_id, user_id))
    if not raw:
        raise HTTPException(status_code=400, detail="No credentials found.")

    raw_text = raw.decode() if isinstance(raw, (bytes, bytearray)) else raw
    creds = json.loads(raw_text)

    # Single-use read — matches the reference. Commit 7 replaces this with
    # persistent credentials + refresh-on-read.
    await delete_key_redis(credentials_key(org_id, user_id))
    return creds
