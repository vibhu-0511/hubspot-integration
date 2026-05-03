"""Item fetch — Part 2 of the assessment.

Pulls contacts / companies / deals from HubSpot's CRM v3 API and maps each
record to an IntegrationItem. Pagination follows HubSpot's `paging.next.after`
cursor.

The object types live in `_OBJECT_SPECS` so adding a new type (tickets,
products, line items) is a one-entry change — the fetch loop is generic.

Async httpx with retry + Retry-After awareness via integrations/_http.
Synthetic group parents are added so the UI can render Contacts → records
like Airtable's Base → Table hierarchy.
"""

import json
import logging
from datetime import datetime
from typing import Any, Optional

import httpx
from fastapi import HTTPException

from integrations._http import APIError, request as http_request
from integrations.hubspot._constants import API_BASE
from integrations.integration_item import IntegrationItem

log = logging.getLogger(__name__)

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
    parent_id: Optional[str] = None,
    parent_name: Optional[str] = None,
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
        parent_id=parent_id,
        parent_path_or_name=parent_name,
        directory=False,
    )


# Pluralization map — English "Company" -> "Companies", not "Companys".
_PLURALS = {"Contact": "Contacts", "Company": "Companies", "Deal": "Deals"}


async def get_items_hubspot(credentials) -> list[IntegrationItem]:
    """Fetch contacts + companies + deals from HubSpot, return a flat list
    with synthetic group parents so the UI can render type-grouped trees."""
    creds = credentials if isinstance(credentials, dict) else json.loads(credentials)
    access_token = creds.get("access_token")
    if not access_token:
        raise HTTPException(status_code=400, detail="Missing access_token")
    hub_id = creds.get("hub_id")

    items: list[IntegrationItem] = []

    async with httpx.AsyncClient(
        headers={"Authorization": f"Bearer {access_token}"}, timeout=15,
    ) as client:
        for spec in _OBJECT_SPECS:
            # Synthetic group parent — Airtable Base -> Table style.
            group_id = f"hubspot_group_{spec['type'].lower()}"
            plural = _PLURALS.get(spec["type"], spec["type"] + "s")
            items.append(
                IntegrationItem(
                    id=group_id,
                    type=f"{spec['type']}Group",
                    name=f"HubSpot {plural}",
                    directory=True,
                )
            )

            after: Optional[str] = None
            page = 0
            while True:
                params = {
                    "limit": _PAGE_SIZE,
                    "properties": ",".join(spec["properties"]),
                }
                if after:
                    params["after"] = after

                try:
                    resp = await http_request(
                        client,
                        "GET",
                        f"{API_BASE}{spec['path']}",
                        params=params,
                    )
                except APIError as exc:
                    # Missing scope shouldn't kill the entire fetch — skip this type.
                    log.warning(
                        "Skipping %s (HubSpot %s): %s",
                        spec["type"], exc.status, exc.body,
                    )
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
                            parent_id=group_id,
                            parent_name=f"HubSpot {plural}",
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
