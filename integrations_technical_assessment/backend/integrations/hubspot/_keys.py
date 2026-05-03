"""Redis key builders for the HubSpot integration."""


def state_replay_key(state_id: str) -> str:
    """Single-use replay guard for an OAuth state token."""
    return f"hubspot_state_replay:{state_id}"


def credentials_key(org_id: str, user_id: str) -> str:
    return f"hubspot_credentials:{org_id}:{user_id}"
