import asyncio
import os
import secrets
from contextlib import asynccontextmanager

import redis.asyncio as redis
from kombu.utils.url import safequote

redis_host = safequote(os.environ.get('REDIS_HOST', 'localhost'))
redis_client = redis.Redis(host=redis_host, port=6379, db=0)

async def add_key_value_redis(key, value, expire=None):
    await redis_client.set(key, value)
    if expire:
        await redis_client.expire(key, expire)

async def get_value_redis(key):
    return await redis_client.get(key)

async def delete_key_redis(key):
    await redis_client.delete(key)


async def set_if_not_exists(key, value, expire=None):
    """SET NX EX — atomic single-shot key. Returns True if the key was set,
    False if it already existed. Used to enforce single-use guards (e.g. an
    OAuth state replay token) without a read-then-write race."""
    ok = await redis_client.set(key, value, nx=True, ex=expire)
    return bool(ok)


# Lua so the unlock is atomic — only the holder of the lock (the one whose
# token matches) deletes the key. Without this, a slow caller could release
# a lock that's already been re-acquired by someone else.
_UNLOCK_LUA = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
else
    return 0
end
"""


@asynccontextmanager
async def redis_lock(key, timeout=30, retry_interval=0.1, retry_timeout=10):
    """Distributed lock via SETNX — `async with redis_lock(key): ...`.

    timeout         max seconds the lock is held (auto-expiry safety net)
    retry_interval  poll cadence while waiting
    retry_timeout   give up after this many seconds of waiting

    The owner token guarantees that release() only deletes a lock we still
    hold. If we time out, the lock auto-expires and another caller takes it.
    """
    token = secrets.token_urlsafe(16)
    deadline = asyncio.get_event_loop().time() + retry_timeout

    while True:
        ok = await redis_client.set(key, token, nx=True, ex=timeout)
        if ok:
            break
        if asyncio.get_event_loop().time() >= deadline:
            raise TimeoutError(f"redis_lock({key}) timed out")
        await asyncio.sleep(retry_interval)

    try:
        yield
    finally:
        try:
            await redis_client.eval(_UNLOCK_LUA, 1, key, token)
        except Exception:
            pass  # lock will auto-expire
