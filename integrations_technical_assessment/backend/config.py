"""Centralized environment configuration.

Source of truth for secrets and per-deployment knobs. Two reasons we don't
read os.environ inline in each module:
  1. one place to grep for required env vars
  2. config.settings is import-cheap and unit-testable (override fields directly)

Auto-loads `.env` from the working directory via python-dotenv so uvicorn,
verify.py, and tests all see the same environment without per-runner
--env-file flags.
"""

import os
from dataclasses import dataclass

from dotenv import load_dotenv

# Idempotent — safe to call from any import path. `override=False` keeps
# real-environment vars winning over .env for prod / CI.
load_dotenv(override=False)


def _env(key: str, default: str = "") -> str:
    return os.environ.get(key, default)


@dataclass(frozen=True)
class Settings:
    hubspot_client_id: str = _env("HUBSPOT_CLIENT_ID")
    hubspot_client_secret: str = _env("HUBSPOT_CLIENT_SECRET")
    hubspot_redirect_uri: str = _env(
        "HUBSPOT_REDIRECT_URI",
        "http://localhost:8000/integrations/hubspot/oauth2callback",
    )
    hubspot_scopes: str = _env(
        "HUBSPOT_SCOPES",
        "oauth crm.objects.contacts.read crm.objects.companies.read "
        "crm.objects.deals.read",
    )
    state_signing_secret: str = _env("STATE_SIGNING_SECRET")
    token_encryption_key: str = _env("TOKEN_ENCRYPTION_KEY")
    frontend_origin: str = _env("FRONTEND_ORIGIN", "http://localhost:3000")


settings = Settings()


def get_settings() -> Settings:
    """Factory for tests/scripts that want a fresh read of os.environ."""
    return Settings()


def require_hubspot_credentials() -> tuple[str, str]:
    """Fail fast if the HubSpot client_id / client_secret aren't set.

    Called at the entry point of any flow that talks to HubSpot, so a
    misconfigured deploy surfaces immediately rather than as a confusing
    400 from HubSpot's token endpoint."""
    if not settings.hubspot_client_id or not settings.hubspot_client_secret:
        raise RuntimeError(
            "HUBSPOT_CLIENT_ID / HUBSPOT_CLIENT_SECRET not configured. "
            "See .env.example."
        )
    return settings.hubspot_client_id, settings.hubspot_client_secret


def require_state_secret() -> str:
    if not settings.state_signing_secret:
        raise RuntimeError(
            "STATE_SIGNING_SECRET not configured. Generate with: "
            "python -c \"import secrets; print(secrets.token_urlsafe(48))\""
        )
    return settings.state_signing_secret
