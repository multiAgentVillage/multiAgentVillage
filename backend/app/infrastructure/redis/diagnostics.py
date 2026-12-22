"""Run-scoped operator capture, independent of the simulation event streams."""
import json

from redis.asyncio import Redis

TTL_SECONDS = 1800
LIMIT = 20


class OutputSamples:
    def __init__(self, redis: Redis):
        self.redis = redis

    @staticmethod
    def _key(run_id: str) -> str:
        return f"campus:debug:invalid-output:{run_id}"

    async def enable(self, run_id: str) -> int:
        # A second operator must not reset the deadline or discard captured samples.
        return await self.redis.eval("""
            if redis.call('exists', KEYS[1]) == 0 then
                redis.call('rpush', KEYS[1], 'enabled')
                redis.call('expire', KEYS[1], ARGV[1])
            end
            return redis.call('ttl', KEYS[1])
        """, 1, self._key(run_id), TTL_SECONDS)

    async def add(self, run_id: str, call_id: str, sample: dict) -> None:
        key = self._key(run_id)
        if not await self.redis.exists(key):
            return
        payload = json.dumps(dict(call_id=call_id, output=sample), ensure_ascii=False)
        if len(payload) > 4096:
            return
        # RPUSHX cannot re-create a disabled/expired key. Keep the latest LIMIT across workers.
        async with self.redis.pipeline(transaction=True) as pipe:
            await pipe.rpushx(key, payload).ltrim(key, -LIMIT, -1).execute()

    async def read(self, run_id: str) -> dict:
        key = self._key(run_id)
        async with self.redis.pipeline(transaction=True) as pipe:
            ttl, rows = await pipe.ttl(key).lrange(key, 0, -1).execute()
        return dict(remaining_seconds=max(0, ttl),
                    samples=[json.loads(row) for row in rows if row != "enabled"])

    async def clear(self, run_id: str) -> None:
        await self.redis.delete(self._key(run_id))
