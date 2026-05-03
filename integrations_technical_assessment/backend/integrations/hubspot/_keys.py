"""Redis key builders for the HubSpot integration.

One module owns the key shape so a `grep` for `hubspot_state:` lands
on a single definition. Refactoring a key (e.g. switching to a hash
slot) becomes a one-place change.
"""


def state_key(org_id: str, user_id: str) -> str:
    return f"hubspot_state:{org_id}:{user_id}"


def credentials_key(org_id: str, user_id: str) -> str:
    return f"hubspot_credentials:{org_id}:{user_id}"
