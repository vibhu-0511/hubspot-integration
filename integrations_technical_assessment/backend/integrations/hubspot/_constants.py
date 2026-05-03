"""Centralized HubSpot endpoints and TTL knobs.

Keeping these in one module instead of sprinkled across oauth/credentials/items
means a HubSpot URL change is a one-file edit, and tests can patch a single
constant rather than chasing literal strings.
"""

AUTHORIZE_URL = "https://app.hubspot.com/oauth/authorize"
TOKEN_URL = "https://api.hubapi.com/oauth/v1/token"
TOKEN_INFO_URL = "https://api.hubapi.com/oauth/v1/access-tokens"
API_BASE = "https://api.hubapi.com"

DEFAULT_SCOPES = (
    "oauth crm.objects.contacts.read "
    "crm.objects.companies.read crm.objects.deals.read"
)

# Refresh access tokens this many seconds before their hard expiry.
REFRESH_BUFFER_SECONDS = 300

# OAuth handshake artifacts are short-lived.
STATE_TTL_SECONDS = 600
CREDENTIALS_TTL_SECONDS = 600
