import os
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
