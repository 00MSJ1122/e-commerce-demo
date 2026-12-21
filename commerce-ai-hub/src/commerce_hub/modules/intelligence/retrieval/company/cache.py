"""Bounded Redis projections for authorized company retrieval, never answers or document text."""

import asyncio
import hmac
import math
import secrets
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError

from commerce_hub.foundation.clock import canonical, digest
from .types import SearchHit

_PROCESS_KEY = secrets.token_bytes(32)
_ALGORITHM = "company-hybrid-rrf60-v1"
_RELEASE = """
if redis.call('get', KEYS[1]) == ARGV[1] then
  return redis.call('del', KEYS[1])
end
return 0
"""


class Projection(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    expires: int
    created: int


class Candidate(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    chunk: str
    version: str
    score: float = Field(gt=0)


class Ranking(Projection):
    candidates: list[Candidate] = Field(min_length=1, max_length=5)
    keywords: int = Field(ge=0, le=20)
    vectors: int = Field(ge=1, le=20)


class Embedding(Projection):
    vector: list[float] = Field(min_length=1024, max_length=1024)


@dataclass(frozen=True)
class Keys:
    retrieval: str
    embedding: str


def corpus_hash(rows):
    # The visible set can shrink even when the active generation has not changed.
    return digest(
        sorted(
            (
                r["chunkId"],
                r["chunkHash"],
                r["versionId"],
                r["contentHash"],
                r["sourceFilename"],
                r["indexed"],
                r["versionConflict"],
            )
            for r in rows
        )
    )


class RetrievalCache:
    def __init__(self, settings, client=None):
        self.settings = settings
        self.secret = settings.redis_cache_signing_key.get_secret_value().encode() or _PROCESS_KEY
        self.client = (
            client
            if client is not None
            else Redis.from_url(
                settings.redis_url.get_secret_value(),
                max_connections=settings.redis_max_connections,
                socket_connect_timeout=settings.redis_connect_timeout_ms / 1000,
                socket_timeout=settings.redis_command_timeout_ms / 1000,
                retry=Retry(NoBackoff(), 0),
            )
        )
        self.failures = 0
        self.retry_after = 0.0

    async def aclose(self):
        await self.client.aclose()

    def keys(self, scope, query, types, active, corpus):
        cfg = self.settings
        # Hash the exact embedding input. Punctuation, case and spaces can change model output.
        query_hash = hmac.digest(self.secret, query.encode(), "sha256").hex()
        prefix = f"commerce:{scope.environment}:{digest(scope.tenant_id)}"
        suffix = f"v{cfg.redis_namespace_version}:{scope.to_wire()['scopeHash']}"
        base = [active, corpus, sorted(types)]
        rank_version = digest(
            [
                base,
                _ALGORITHM,
                cfg.knowledge_company_engine,
                cfg.knowledge_dense_min_score,
                cfg.knowledge_bm25_min_terms,
                cfg.cache_retrieval_ttl_seconds,
            ]
        )
        vector_version = digest([base, "query-raw-v1", cfg.cache_embedding_ttl_seconds])
        return Keys(
            f"{prefix}:retrieval:{suffix}:{rank_version}:{query_hash}",
            f"{prefix}:embedding:{suffix}:{vector_version}:{query_hash}",
        )

    async def _command(self, command, *args, **kwargs):
        if time.monotonic() < self.retry_after:
            return None
        try:
            async with asyncio.timeout(self.settings.redis_command_timeout_ms / 1000):
                result = await command(*args, **kwargs)
        except (OSError, RedisError, TimeoutError):
            self.failures += 1
            if self.failures >= 3:
                self.retry_after = time.monotonic() + 10
            return None
        self.failures = 0
        return result

    def _sign(self, key, payload):
        return hmac.digest(self.secret, key.encode() + b"\n" + payload, "sha256").hex().encode()

    async def _read(self, key, model, ttl):
        limit = self.settings.cache_max_value_bytes
        raw = await self._command(self.client.getrange, key, 0, limit)
        if raw is None:
            return "BYPASS", None
        if not raw or len(raw) > limit:
            return "MISS", None
        signature, _, payload = raw.partition(b"\n")
        if not hmac.compare_digest(signature, self._sign(key, payload)):
            return "MISS", None
        try:
            entry = model.model_validate_json(payload)
        except ValidationError:
            return "MISS", None
        jitter_limit = min(300 if model is Embedding else 30, ttl // 10)
        if not (entry.created <= time.time() < entry.expires <= entry.created + ttl + jitter_limit):
            return "MISS", None
        return "HIT", entry

    async def _write(self, key, ttl, **data):
        jitter = min(300 if "vector" in data else 30, ttl // 10)
        seconds = ttl + secrets.randbelow(jitter + 1)
        now = int(time.time())
        payload = canonical(dict(data, created=now, expires=now + seconds)).encode()
        raw = self._sign(key, payload) + b"\n" + payload
        if len(raw) > self.settings.cache_max_value_bytes:
            return False
        return bool(await self._command(self.client.set, key, raw, ex=seconds))

    async def ranking(self, keys, visible, diagnostics):
        state, value = await self._read(keys.retrieval, Ranking, self.settings.cache_retrieval_ttl_seconds)
        diagnostics["cacheState"] = state
        if value is None:
            return None
        hits = []
        for item in value.candidates:
            row = visible.get(item.chunk)
            if not row or row["versionId"] != item.version or any(h.chunk_id == item.chunk for h in hits):
                diagnostics["cacheState"] = "MISS"
                return None
            hits.append(SearchHit(item.chunk, row["id"], item.score, "RRF"))
        diagnostics.update(
            keywordHitCount=value.keywords, vectorHitCount=value.vectors, cacheCreatedAt=value.created
        )
        return hits

    async def embedding(self, keys, diagnostics):
        ttl = self.settings.cache_embedding_ttl_seconds
        if not ttl or diagnostics["cacheState"] == "BYPASS":
            return None
        state, value = await self._read(keys.embedding, Embedding, ttl)
        diagnostics["embeddingCacheState"] = state
        if value is None:
            return None
        norm = sum(n * n for n in value.vector)
        if not math.isfinite(norm) or norm <= 0:
            diagnostics["embeddingCacheState"] = "MISS"
            return None
        return value.vector

    async def store(self, keys, ranked, visible, diagnostics, dense):
        if not ranked or diagnostics["mode"] != "HYBRID" or diagnostics["cacheState"] != "MISS":
            return
        if diagnostics["embeddingCacheState"] == "MISS":
            diagnostics["embeddingCacheStored"] = await self._write(
                keys.embedding, self.settings.cache_embedding_ttl_seconds, vector=dense
            )
        items = [
            dict(chunk=h.chunk_id, version=visible[h.chunk_id]["versionId"], score=h.score) for h in ranked
        ]
        diagnostics["cacheStored"] = await self._write(
            keys.retrieval,
            self.settings.cache_retrieval_ttl_seconds,
            candidates=items,
            keywords=diagnostics["keywordHitCount"],
            vectors=diagnostics["vectorHitCount"],
        )

    @asynccontextmanager
    async def refresh(self, keys, diagnostics):
        """One bounded recheck for contenders. Never make a read depend on lock ownership."""
        if not self.settings.redis_soft_lock_enabled or diagnostics["cacheState"] != "MISS":
            yield False
            return
        token = secrets.token_hex(16)
        lock = keys.retrieval + ":refresh"
        acquired = await self._command(
            self.client.set, lock, token, nx=True, px=self.settings.redis_lock_ttl_ms
        )
        if not acquired:
            await asyncio.sleep(0.08)
            yield True
            return
        try:
            yield False
        finally:
            await self._command(self.client.eval, _RELEASE, 1, lock, token)
