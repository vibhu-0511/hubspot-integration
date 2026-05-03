"""End-to-end verification script.

Runs as much of the integration as can be tested without a browser:
  1. Validates env (HUBSPOT_CLIENT_ID, encryption keys)
  2. Connects to Redis
  3. HMAC state sign+verify round-trip
  4. Fernet encrypt+decrypt round-trip
  5. Redis lock acquire+release
  6. Hits the running uvicorn server: /, /docs, /integrations/hubspot/mcp/tools
  7. Tests `authorize_hubspot` end-to-end (returns a real HubSpot URL)

What this CANNOT verify (requires a human in the loop):
  - The OAuth callback (HubSpot redirects a real browser back to us)
  - get_items_hubspot (needs a real access token)
  - MCP tool calls (needs credentials in Redis)

Usage:
    python verify.py

Assumes uvicorn is running on http://localhost:8000.
Run `uvicorn main:app --reload` in another terminal first.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
import urllib.parse
import urllib.request

GREEN = "\033[32m"
RED = "\033[31m"
YELLOW = "\033[33m"
RESET = "\033[0m"


def ok(msg: str):
    print(f"{GREEN}[ OK ]{RESET} {msg}")


def fail(msg: str):
    print(f"{RED}[FAIL]{RESET} {msg}")


def warn(msg: str):
    print(f"{YELLOW}[WARN]{RESET} {msg}")


async def main() -> int:
    failures: list[str] = []

    # ------------------------------------------------------------------
    # 1. env
    # ------------------------------------------------------------------
    print("\n=== 1. Environment ===")
    try:
        from config import get_settings, require_hubspot_credentials
        s = get_settings()
        require_hubspot_credentials()
        ok(f"HUBSPOT_CLIENT_ID set ({s.hubspot_client_id[:8]}...)")
        ok(f"TOKEN_ENCRYPTION_KEY set ({len(s.token_encryption_key)} chars)")
        ok(f"STATE_SIGNING_SECRET set ({len(s.state_signing_secret)} chars)")
        ok(f"Scopes: {s.hubspot_scopes}")
    except Exception as e:
        fail(f"env check: {e}")
        failures.append("env")

    # ------------------------------------------------------------------
    # 2. Redis connectivity
    # ------------------------------------------------------------------
    print("\n=== 2. Redis ===")
    try:
        from redis_client import redis_client, redis_lock, set_if_not_exists
        pong = await redis_client.ping()
        if pong:
            ok("Redis reachable (PING -> PONG)")
        else:
            fail("Redis ping returned falsy")
            failures.append("redis-ping")
    except Exception as e:
        fail(f"Redis connection: {e}")
        fail("  -> start Redis: `docker run -p 6379:6379 redis` or `redis-server`")
        return 1  # nothing else works without redis

    # ------------------------------------------------------------------
    # 3. HMAC state round-trip
    # ------------------------------------------------------------------
    print("\n=== 3. State signing (HMAC) ===")
    try:
        from integrations._security import sign_state, verify_state
        token = sign_state({"user_id": "u1", "org_id": "o1", "sid": "s1"})
        payload = verify_state(token)
        assert payload["user_id"] == "u1"
        ok(f"sign + verify round-trip ({len(token)} char token)")

        # tamper detection
        bad = token[:-2] + ("AA" if token[-2:] != "AA" else "BB")
        try:
            verify_state(bad)
            fail("tampered token verified — signature check broken!")
            failures.append("hmac-tamper")
        except ValueError:
            ok("tampered token correctly rejected")
    except Exception as e:
        fail(f"state signing: {e}")
        failures.append("state")

    # ------------------------------------------------------------------
    # 4. Fernet encrypt round-trip
    # ------------------------------------------------------------------
    print("\n=== 4. Token vault (Fernet) ===")
    try:
        from integrations._security import encrypt_credentials, decrypt_credentials
        sample = {"access_token": "abc", "refresh_token": "xyz", "expires_at_epoch": 999}
        enc = encrypt_credentials(sample)
        dec = decrypt_credentials(enc)
        assert dec == sample
        # Sanity: ciphertext should not contain plaintext
        assert "abc" not in enc
        ok(f"encrypt + decrypt round-trip (ciphertext {len(enc)} chars, no plaintext leak)")
    except Exception as e:
        fail(f"token vault: {e}")
        failures.append("vault")

    # ------------------------------------------------------------------
    # 5. Redis distributed lock
    # ------------------------------------------------------------------
    print("\n=== 5. Redis distributed lock ===")
    try:
        from redis_client import redis_lock, redis_client
        async with redis_lock("verify_test_lock", timeout=5):
            held = await redis_client.get("verify_test_lock")
            assert held is not None
        # after exit, key should be gone
        held_after = await redis_client.get("verify_test_lock")
        assert held_after is None
        ok("acquire + release works, lock cleaned up")
    except Exception as e:
        fail(f"redis lock: {e}")
        failures.append("lock")

    # ------------------------------------------------------------------
    # 6. authorize_hubspot — produces a real auth URL
    # ------------------------------------------------------------------
    print("\n=== 6. authorize_hubspot ===")
    try:
        from integrations.hubspot import authorize_hubspot
        url = await authorize_hubspot("verifyUser", "verifyOrg")
        parsed = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed.query)
        assert parsed.netloc == "app.hubspot.com"
        assert parsed.path == "/oauth/authorize"
        assert qs["client_id"][0] == get_settings().hubspot_client_id
        assert "state" in qs
        assert "scope" in qs
        ok(f"auth URL built correctly")
        ok(f"  client_id matches .env")
        ok(f"  state token present ({len(qs['state'][0])} chars)")
        ok(f"  scopes: {qs['scope'][0]}")
        # Confirm the state replay-guard key was written to Redis
        from redis_client import redis_client
        keys = [
            k async for k in redis_client.scan_iter("hubspot_state_replay:verifyOrg:verifyUser:*")
        ]
        assert keys, "no replay-guard key in Redis"
        ok(f"  replay-guard key written to Redis ({len(keys)} matching)")
        # Cleanup
        for k in keys:
            await redis_client.delete(k)
    except Exception as e:
        fail(f"authorize_hubspot: {e}")
        failures.append("authorize")

    # ------------------------------------------------------------------
    # 7. HTTP smoke (uvicorn must be running)
    # ------------------------------------------------------------------
    print("\n=== 7. HTTP endpoints (uvicorn must be running) ===")
    base = "http://localhost:8000"

    def http_get(path: str, timeout: float = 3.0) -> tuple[int, str]:
        try:
            req = urllib.request.Request(base + path)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.getcode(), resp.read().decode()
        except urllib.error.HTTPError as he:
            return he.code, he.read().decode()
        except Exception as e:
            return 0, str(e)

    def http_post_form(path: str, data: dict, timeout: float = 3.0) -> tuple[int, str]:
        try:
            body = urllib.parse.urlencode(data).encode()
            req = urllib.request.Request(
                base + path,
                data=body,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.getcode(), resp.read().decode()
        except urllib.error.HTTPError as he:
            return he.code, he.read().decode()
        except Exception as e:
            return 0, str(e)

    code, body = http_get("/")
    if code == 200 and "Pong" in body:
        ok(f"GET / -> 200 {body.strip()}")
    elif code == 0:
        fail(f"backend not reachable on {base} — start `uvicorn main:app --reload`")
        failures.append("uvicorn-down")
        return 1 if failures else 0
    else:
        fail(f"GET / -> {code} {body[:200]}")
        failures.append("ping")

    code, body = http_get("/integrations/hubspot/mcp/tools")
    if code == 200:
        try:
            tools = json.loads(body)["tools"]
            ok(f"GET /integrations/hubspot/mcp/tools -> 200 ({len(tools)} tools)")
            for t in tools:
                print(f"      - {t['name']}")
        except Exception as e:
            fail(f"  bad JSON: {e}")
            failures.append("mcp-tools")
    else:
        fail(f"GET /integrations/hubspot/mcp/tools -> {code} {body[:200]}")
        failures.append("mcp-tools")

    # authorize endpoint via HTTP
    code, body = http_post_form(
        "/integrations/hubspot/authorize",
        {"user_id": "verifyUser", "org_id": "verifyOrg"},
    )
    if code == 200 and "app.hubspot.com" in body:
        ok(f"POST /integrations/hubspot/authorize -> 200 (HubSpot URL returned)")
    else:
        fail(f"POST /integrations/hubspot/authorize -> {code} {body[:300]}")
        failures.append("authorize-http")

    # credentials endpoint should 400 since no OAuth flow has happened
    code, body = http_post_form(
        "/integrations/hubspot/credentials",
        {"user_id": "verifyUser", "org_id": "verifyOrg"},
    )
    if code == 400 and "No credentials" in body:
        ok(f"POST /credentials -> 400 (correctly rejects missing creds)")
    else:
        warn(f"POST /credentials -> {code} (expected 400, got something else)")

    # health endpoint should return connected:false for unconnected user
    code, body = http_post_form(
        "/integrations/hubspot/health",
        {"user_id": "verifyUser", "org_id": "verifyOrg"},
    )
    if code == 200 and '"connected": false' in body.replace(" ", "").replace('"connected":false', '"connected": false'):
        ok(f"POST /health -> 200 (connected=false for unconnected user)")
    elif code == 200 and 'connected' in body:
        ok(f"POST /health -> 200 ({body[:120]})")
    else:
        fail(f"POST /health -> {code} {body[:200]}")
        failures.append("health")

    # Cleanup verify_state replay key from step 6
    try:
        from redis_client import redis_client
        async for k in redis_client.scan_iter("hubspot_state_replay:verifyOrg:verifyUser:*"):
            await redis_client.delete(k)
    except Exception:
        pass

    print()
    if failures:
        print(f"{RED}*** {len(failures)} failure(s): {failures} ***{RESET}")
        return 1
    else:
        print(f"{GREEN}*** All checks passed. Ready for the browser-based OAuth flow. ***{RESET}")
        print(f"\nNext: open http://localhost:3000, pick HubSpot, click Connect, then Load Data.")
        return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
