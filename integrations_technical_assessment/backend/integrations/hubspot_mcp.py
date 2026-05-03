"""HubSpot MCP tool surface.

Exposes HubSpot as a small set of callable tools for VectorShift workflow
nodes / agents. Same auth + data path as the OAuth-backed REST endpoints —
this module is just a thinner projection of `integrations.hubspot`.

Two endpoints (registered in main.py):
    GET  /integrations/hubspot/mcp/tools  → list tool definitions
    POST /integrations/hubspot/mcp/call   → invoke one by name

Tool definitions follow MCP conventions (name, description, JSON-schema input).
"""

from __future__ import annotations

import logging
from typing import Awaitable, Callable

import httpx
from fastapi import HTTPException

from integrations._http import APIError, request as http_request
from integrations.hubspot import (
    API_BASE,
    get_hubspot_credentials_internal,
)

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Tool definitions
# ---------------------------------------------------------------------------

TOOL_DEFS: list[dict] = [
    {
        "name": "hubspot_search_contacts",
        "description": (
            "Search HubSpot contacts by a free-text query against email, "
            "name, and company. Returns up to `limit` contacts."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Free-text search"},
                "limit": {"type": "integer", "default": 10, "minimum": 1, "maximum": 100},
            },
            "required": ["query"],
        },
    },
    {
        "name": "hubspot_get_contact",
        "description": "Fetch a single HubSpot contact by id with rich properties.",
        "input_schema": {
            "type": "object",
            "properties": {"id": {"type": "string"}},
            "required": ["id"],
        },
    },
    {
        "name": "hubspot_list_companies",
        "description": "List recent HubSpot companies (paginated).",
        "input_schema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "default": 25, "minimum": 1, "maximum": 100},
                "after": {"type": "string", "description": "Pagination cursor"},
            },
        },
    },
    {
        "name": "hubspot_search_deals_by_stage",
        "description": "List HubSpot deals filtered by deal stage id.",
        "input_schema": {
            "type": "object",
            "properties": {
                "stage": {"type": "string", "description": "HubSpot dealstage id"},
                "limit": {"type": "integer", "default": 25, "minimum": 1, "maximum": 100},
            },
            "required": ["stage"],
        },
    },
    {
        "name": "hubspot_get_company_with_associations",
        "description": (
            "Fetch a HubSpot company by id along with associated contacts and "
            "deals — useful for account-level context in an LLM prompt."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"id": {"type": "string"}},
            "required": ["id"],
        },
    },
]


def list_tools() -> dict:
    return {"tools": TOOL_DEFS}


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------

async def _bearer_client(user_id: str, org_id: str) -> tuple[httpx.AsyncClient, dict]:
    creds = await get_hubspot_credentials_internal(user_id, org_id)
    return (
        httpx.AsyncClient(
            headers={"Authorization": f"Bearer {creds['access_token']}"},
            timeout=15,
        ),
        creds,
    )


async def _search_contacts(args: dict, user_id: str, org_id: str) -> dict:
    query = args.get("query", "")
    limit = min(int(args.get("limit", 10)), 100)
    client, _ = await _bearer_client(user_id, org_id)
    async with client:
        resp = await http_request(
            client,
            "POST",
            f"{API_BASE}/crm/v3/objects/contacts/search",
            json={
                "query": query,
                "limit": limit,
                "properties": ["firstname", "lastname", "email", "company", "phone"],
            },
        )
    return resp.json()


async def _get_contact(args: dict, user_id: str, org_id: str) -> dict:
    contact_id = args["id"]
    client, _ = await _bearer_client(user_id, org_id)
    async with client:
        resp = await http_request(
            client,
            "GET",
            f"{API_BASE}/crm/v3/objects/contacts/{contact_id}",
            params={
                "properties": "firstname,lastname,email,company,phone,jobtitle,lifecyclestage,createdate,lastmodifieddate"
            },
        )
    return resp.json()


async def _list_companies(args: dict, user_id: str, org_id: str) -> dict:
    limit = min(int(args.get("limit", 25)), 100)
    params = {
        "limit": limit,
        "properties": "name,domain,industry,city,country,createdate",
    }
    if args.get("after"):
        params["after"] = args["after"]
    client, _ = await _bearer_client(user_id, org_id)
    async with client:
        resp = await http_request(
            client,
            "GET",
            f"{API_BASE}/crm/v3/objects/companies",
            params=params,
        )
    return resp.json()


async def _search_deals_by_stage(args: dict, user_id: str, org_id: str) -> dict:
    stage = args["stage"]
    limit = min(int(args.get("limit", 25)), 100)
    client, _ = await _bearer_client(user_id, org_id)
    async with client:
        resp = await http_request(
            client,
            "POST",
            f"{API_BASE}/crm/v3/objects/deals/search",
            json={
                "filterGroups": [
                    {
                        "filters": [
                            {"propertyName": "dealstage", "operator": "EQ", "value": stage}
                        ]
                    }
                ],
                "limit": limit,
                "properties": ["dealname", "amount", "dealstage", "pipeline", "closedate"],
            },
        )
    return resp.json()


async def _get_company_with_associations(args: dict, user_id: str, org_id: str) -> dict:
    company_id = args["id"]
    client, _ = await _bearer_client(user_id, org_id)
    async with client:
        company_resp = await http_request(
            client,
            "GET",
            f"{API_BASE}/crm/v3/objects/companies/{company_id}",
            params={
                "properties": "name,domain,industry,city,country,description",
                "associations": "contacts,deals",
            },
        )
    return company_resp.json()


HANDLERS: dict[str, Callable[[dict, str, str], Awaitable[dict]]] = {
    "hubspot_search_contacts": _search_contacts,
    "hubspot_get_contact": _get_contact,
    "hubspot_list_companies": _list_companies,
    "hubspot_search_deals_by_stage": _search_deals_by_stage,
    "hubspot_get_company_with_associations": _get_company_with_associations,
}


async def call_tool(tool: str, arguments: dict, user_id: str, org_id: str) -> dict:
    handler = HANDLERS.get(tool)
    if handler is None:
        raise HTTPException(status_code=404, detail=f"Unknown tool: {tool}")
    try:
        result = await handler(arguments or {}, user_id, org_id)
    except APIError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.body) from exc
    return {"tool": tool, "result": result}
