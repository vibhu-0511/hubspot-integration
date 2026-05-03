"""Item fetch — Part 2 of the assessment.

Pulls contacts / companies / deals from HubSpot's CRM v3 API and maps each
record to an IntegrationItem. Pagination follows HubSpot's `paging.next.after`
cursor.

The object types live in `_OBJECT_SPECS` so adding a new type (tickets,
products, line items) is a one-entry change — the fetch loop is generic.

This commit uses sync `requests` to match the Notion/Airtable reference style.
Commit 8 migrates the whole module to async httpx with retry + Retry-After.
"""

import json
from datetime import datetime
from typing import Any, Optional

import requests
from fastapi import HTTPException

from integrations.hubspot._constants import API_BASE
from integrations.integration_item import IntegrationItem

# One row per HubSpot object type. Adding a new object means adding one entry.
_OBJECT_SPECS = [
    {
        "type": "Contact",
        "path": "/crm/v3/objects/contacts",
        "properties": ["firstname", "lastname", "email", "company", "phone"],
        "url_template": "https://app.hubspot.com/contacts/{hub_id}/contact/{id}",
        "name_fn": lambda p: (
            f"{p.get('firstname', '').strip()} {p.get('lastname', '').strip()}".strip()
            or p.get("email")
            or "Unnamed contact"
        ),
    },
    {
        "type": "Company",
        "path": "/crm/v3/objects/companies",
        "properties": ["name", "domain", "industry", "city", "country"],
        "url_template": "https://app.hubspot.com/contacts/{hub_id}/company/{id}",
        "name_fn": lambda p: p.get("name") or p.get("domain") or "Unnamed company",
    },
    {
        "type": "Deal",
        "path": "/crm/v3/objects/deals",
        "properties": ["dealname", "amount", "dealstage", "pipeline", "closedate"],
        "url_template": "https://app.hubspot.com/contacts/{hub_id}/deal/{id}",
        "name_fn": lambda p: p.get("dealname") or "Unnamed deal",
    },
]

# Page-count safety net: 10 pages * 100 = 1000 records per object type.
# Production would stream / queue full sync via a worker — see README §Production notes.
_MAX_PAGES_PER_TYPE = 10
_PAGE_SIZE = 100


def _parse_dt(value: Any) -> Optional[datetime]:
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def create_integration_item_metadata_object(
    record: dict,
    item_type: str,
    *,
    hub_id: Optional[int],
    url_template: str,
    name_fn,
) -> IntegrationItem:
    """Map one HubSpot CRM record to an IntegrationItem."""
    props = record.get("properties", {}) or {}
    record_id = record.get("id")
    return IntegrationItem(
        id=f"hubspot_{item_type.lower()}_{record_id}",
        type=item_type,
        name=name_fn(props),
        creation_time=_parse_dt(record.get("createdAt")),
        last_modified_time=_parse_dt(record.get("updatedAt")),
        url=url_template.format(hub_id=hub_id or "", id=record_id) if hub_id else None,
    )


async def get_items_hubspot(credentials) -> list[IntegrationItem]:
    """Fetch contacts + companies + deals from HubSpot, return a flat list."""
    creds = credentials if isinstance(credentials, dict) else json.loads(credentials)
    access_token = creds.get("access_token")
    if not access_token:
        raise HTTPException(status_code=400, detail="Missing access_token")
    hub_id = creds.get("hub_id")

    items: list[IntegrationItem] = []
    headers = {"Authorization": f"Bearer {access_token}"}

    for spec in _OBJECT_SPECS:
        after: Optional[str] = None
        page = 0
        while True:
            params = {
                "limit": _PAGE_SIZE,
                "properties": ",".join(spec["properties"]),
            }
            if after:
                params["after"] = after

            resp = requests.get(
                f"{API_BASE}{spec['path']}",
                headers=headers,
                params=params,
                timeout=15,
            )
            if resp.status_code != 200:
                # Missing scope shouldn't kill the entire fetch — skip this type.
                break

            payload = resp.json()
            for record in payload.get("results", []):
                items.append(
                    create_integration_item_metadata_object(
                        record,
                        spec["type"],
                        hub_id=hub_id,
                        url_template=spec["url_template"],
                        name_fn=spec["name_fn"],
                    )
                )

            after = payload.get("paging", {}).get("next", {}).get("after")
            page += 1
            if not after or page >= _MAX_PAGES_PER_TYPE:
                break

    print(f"[hubspot] fetched {len(items)} integration items")
    for item in items:
        print(f"  - [{item.type}] {item.name}  id={item.id}")

    return items
