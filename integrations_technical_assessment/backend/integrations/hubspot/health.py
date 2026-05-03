"""Stub for the per-connection /health endpoint.

Commit 10 fills this in — token expiry, scopes, hub_id, sample item counts.
Routes are wired in main.py at the same commit.
"""


async def get_hubspot_health(user_id: str, org_id: str) -> dict:
    return {"connected": False, "provider": "hubspot"}
