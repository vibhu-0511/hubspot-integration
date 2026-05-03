"""Item fetch — Part 2 of the assessment.

Pulls contacts / companies / deals from HubSpot's CRM v3 API and maps each
record to an IntegrationItem. Pagination follows HubSpot's `paging.next.after`
cursor.

Two perf properties matter here:

  1. The three CRM object-type fetches run concurrently via asyncio.gather
     instead of in a sequential for-loop. The slowest single fetch sets
     wall time, not the sum.

  2. Results are cached in Redis (key = hub_id) for ITEMS_CACHE_TTL
     seconds. First click is HubSpot-API-bound (~1-2s on a clean account);
     repeated clicks within the TTL window serve from Redis (~20ms).
     Production would invalidate on webhook delta events instead of TTL.

The object types live in `_OBJECT_SPECS` so adding a new type (tickets,
products, line items) is a one-entry change — the fetch loop is generic.
"""

import asyncio
import json
import logging
from datetime import datetime
from typing import Any, Optional

import httpx
from fastapi import HTTPException

from integrations._http import APIError, request as http_request
from integrations.hubspot._constants import API_BASE
from integrations.integration_item import IntegrationItem
from redis_client import add_key_value_redis, get_value_redis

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

_PLURALS = {"Contact": "Contacts", "Company": "Companies", "Deal": "Deals"}

_MAX_PAGES_PER_TYPE = 10
_PAGE_SIZE = 100

ITEMS_CACHE_TTL = 60  # seconds


def _items_cache_key(hub_id) -> str:
    return f"hubspot_items_cache:{hub_id}"


def _parse_dt(value: Any) -> Optional[datetime]:
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _to_cache_blob(items: list[IntegrationItem]) -> str:
    """JSON-serialize a list of IntegrationItem objects for Redis storage.
    datetime fields are encoded as ISO strings."""
    payload = []
    for item in items:
        d = dict(vars(item))
        for key in ("creation_time", "last_modified_time"):
            v = d.get(key)
            if isinstance(v, datetime):
                d[key] = v.isoformat()
        payload.append(d)
    return json.dumps(payload)


def _from_cache_blob(blob: str) -> list[IntegrationItem]:
    """Inverse of _to_cache_blob. ISO datetime strings stay as strings — the
    frontend renders type/name only, and FastAPI serializes either form
    identically on the wire."""
    return [IntegrationItem(**d) for d in json.loads(blob)]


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


async def _fetch_object_type(
    client: httpx.AsyncClient,
    spec: dict,
    hub_id,
) -> list[IntegrationItem]:
    """Fetch all records for one HubSpot object type (paginated).

    Returns the synthetic group parent + child items as a flat list so the
    caller can extend(...) into the final result without per-type logic."""
    items: list[IntegrationItem] = []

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

    return items


async def get_items_hubspot(credentials) -> list[IntegrationItem]:
    """Fetch contacts + companies + deals from HubSpot, return a flat list
    with synthetic group parents.

    Cache hit: ~20ms (Redis read + JSON parse).
    Cache miss: parallel fetch of all 3 object types, bounded by the
    slowest single HubSpot API call (~1-2s)."""
    creds = credentials if isinstance(credentials, dict) else json.loads(credentials)
    access_token = creds.get("access_token")
    if not access_token:
        raise HTTPException(status_code=400, detail="Missing access_token")
    hub_id = creds.get("hub_id")

    # Cache hit: serve immediately. Keyed on hub_id so different connected
    # portals don't share cached data.
    if hub_id:
        cached = await get_value_redis(_items_cache_key(hub_id))
        if cached:
            cached_text = cached.decode() if isinstance(cached, (bytes, bytearray)) else cached
            items = _from_cache_blob(cached_text)
            print(f"[hubspot] fetched {len(items)} integration items (cache hit)")
            return items

    # Cache miss: fetch all object types in parallel.
    async with httpx.AsyncClient(
        headers={"Authorization": f"Bearer {access_token}"}, timeout=15,
    ) as client:
        per_type = await asyncio.gather(
            *[_fetch_object_type(client, spec, hub_id) for spec in _OBJECT_SPECS]
        )

    items: list[IntegrationItem] = []
    for type_items in per_type:
        items.extend(type_items)

    if hub_id:
        await add_key_value_redis(
            _items_cache_key(hub_id),
            _to_cache_blob(items),
            expire=ITEMS_CACHE_TTL,
        )

    print(f"[hubspot] fetched {len(items)} integration items")
    for item in items:
        print(f"  - [{item.type}] {item.name}  id={item.id}")

    return items
