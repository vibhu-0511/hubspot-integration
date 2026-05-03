"""Stub for Part 2 of the assessment.

Commit 2 implements `get_items_hubspot` end-to-end (contacts/companies/deals
mapped to IntegrationItem). This file exists at commit 1 so the package
shape — and `main.py`'s import — is stable from the start.
"""

from integrations.integration_item import IntegrationItem  # noqa: F401


async def get_items_hubspot(credentials) -> list:
    return []
