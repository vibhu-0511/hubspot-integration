import json

from fastapi import FastAPI, Form, Request
from fastapi.middleware.cors import CORSMiddleware

from integrations.airtable import authorize_airtable, get_items_airtable, oauth2callback_airtable, get_airtable_credentials
from integrations.notion import authorize_notion, get_items_notion, oauth2callback_notion, get_notion_credentials
from integrations.hubspot import (
    authorize_hubspot,
    get_hubspot_credentials,
    get_hubspot_health,
    get_items_hubspot,
    oauth2callback_hubspot,
)
from integrations.hubspot_mcp import call_tool as mcp_call_tool, list_tools as mcp_list_tools

app = FastAPI()

origins = [
    "http://localhost:3000",  # React app address
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get('/')
def read_root():
    return {'Ping': 'Pong'}


# Airtable
@app.post('/integrations/airtable/authorize')
async def authorize_airtable_integration(user_id: str = Form(...), org_id: str = Form(...)):
    return await authorize_airtable(user_id, org_id)

@app.get('/integrations/airtable/oauth2callback')
async def oauth2callback_airtable_integration(request: Request):
    return await oauth2callback_airtable(request)

@app.post('/integrations/airtable/credentials')
async def get_airtable_credentials_integration(user_id: str = Form(...), org_id: str = Form(...)):
    return await get_airtable_credentials(user_id, org_id)

@app.post('/integrations/airtable/load')
async def get_airtable_items(credentials: str = Form(...)):
    return await get_items_airtable(credentials)


# Notion
@app.post('/integrations/notion/authorize')
async def authorize_notion_integration(user_id: str = Form(...), org_id: str = Form(...)):
    return await authorize_notion(user_id, org_id)

@app.get('/integrations/notion/oauth2callback')
async def oauth2callback_notion_integration(request: Request):
    return await oauth2callback_notion(request)

@app.post('/integrations/notion/credentials')
async def get_notion_credentials_integration(user_id: str = Form(...), org_id: str = Form(...)):
    return await get_notion_credentials(user_id, org_id)

@app.post('/integrations/notion/load')
async def get_notion_items(credentials: str = Form(...)):
    return await get_items_notion(credentials)

# HubSpot
@app.post('/integrations/hubspot/authorize')
async def authorize_hubspot_integration(user_id: str = Form(...), org_id: str = Form(...)):
    return await authorize_hubspot(user_id, org_id)

@app.get('/integrations/hubspot/oauth2callback')
async def oauth2callback_hubspot_integration(request: Request):
    return await oauth2callback_hubspot(request)

@app.post('/integrations/hubspot/credentials')
async def get_hubspot_credentials_integration(user_id: str = Form(...), org_id: str = Form(...)):
    return await get_hubspot_credentials(user_id, org_id)

@app.post('/integrations/hubspot/get_hubspot_items')
async def load_hubspot_items_integration(credentials: str = Form(...)):
    """Spec route name. /load below is an alias kept consistent with the
    other providers so the React data-form can use a single URL pattern."""
    return await get_items_hubspot(credentials)

@app.post('/integrations/hubspot/load')
async def load_hubspot_items_alias(credentials: str = Form(...)):
    return await get_items_hubspot(credentials)


@app.post('/integrations/hubspot/health')
async def hubspot_health(user_id: str = Form(...), org_id: str = Form(...)):
    return await get_hubspot_health(user_id, org_id)


@app.get('/integrations/hubspot/mcp/tools')
async def hubspot_mcp_tools():
    return mcp_list_tools()


@app.post('/integrations/hubspot/mcp/call')
async def hubspot_mcp_call(
    user_id: str = Form(...),
    org_id: str = Form(...),
    tool: str = Form(...),
    arguments: str = Form("{}"),
):
    try:
        args = json.loads(arguments) if arguments else {}
    except json.JSONDecodeError:
        args = {}
    return await mcp_call_tool(tool, args, user_id, org_id)
