"""HubSpot integration package.

The public API is re-exported here so callers (main.py, hubspot_mcp.py)
can `from integrations.hubspot import authorize_hubspot, ...` without
caring about the internal module layout.

Module map:
  _constants.py    HubSpot URLs and timeout/TTL knobs
  _keys.py         Redis key builders (one place to grep)
  oauth.py         authorize_hubspot, oauth2callback_hubspot
  credentials.py   get_hubspot_credentials, refresh, expiry
  items.py         get_items_hubspot, IntegrationItem mapper
  health.py        get_hubspot_health (per-connection telemetry)
"""

from integrations.hubspot._constants import API_BASE
from integrations.hubspot.credentials import (
    get_hubspot_credentials,
    get_hubspot_credentials_internal,
)
from integrations.hubspot.health import get_hubspot_health
from integrations.hubspot.items import get_items_hubspot
from integrations.hubspot.oauth import authorize_hubspot, oauth2callback_hubspot

__all__ = [
    "API_BASE",
    "authorize_hubspot",
    "oauth2callback_hubspot",
    "get_hubspot_credentials",
    "get_hubspot_credentials_internal",
    "get_items_hubspot",
    "get_hubspot_health",
]
