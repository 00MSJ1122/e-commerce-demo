import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError
from redis.exceptions import ConnectionError

from commerce_hub.bootstrap.settings import Settings
from commerce_hub.contracts.identity import AuthorizedScope
from commerce_hub.modules.intelligence.retrieval.company.cache import RetrievalCache, corpus_hash
from commerce_hub.modules.intelligence.retrieval.company.types import SearchHit


def config(**changes):
    return Settings(
        _env_file=None,
        knowledge_retrieval_mode="HYBRID",
        redis_enabled=True,
        retrieval_cache_enabled=True,
        **changes,
    )


SCOPE = AuthorizedScope("employee", "tenant", "sandbox", ("store",), 1)
ROW = {
    "id": "section",
    "chunkId": "id1",
    "versionId": "v1",
    "chunkHash": "hash",
    "contentHash": "parent",
    "sourceFilename": "private.md",
    "indexed": True,
    "versionConflict": False,
    "text": "secret text",
}
ACTIVE = {"id": "g1", "model": "bge", "digest": "model1", "dimension": 1024}
QUERY = "employee unique question"


def keys(cache, scope=SCOPE, query=QUERY, types=("POLICY",), active=ACTIVE, row=ROW):
    return cache.keys(scope, query, types, active, corpus_hash([row]))


def test_opaque_keys_follow_scope_acl_generation_and_policy():
    cache = RetrievalCache(config(), AsyncMock())
    base = keys(cache)
    for item in (base.retrieval, base.embedding):
        for text in (QUERY, "tenant", "employee", "store", "private.md", "secret text"):
            assert text not in item
    for other in [
        keys(cache, replace(SCOPE, actor_id="other")),
        keys(cache, replace(SCOPE, tenant_id="other")),
        keys(cache, replace(SCOPE, environment="other")),
        keys(cache, replace(SCOPE, auth_epoch=2)),
        keys(cache, replace(SCOPE, store_ids=("elsewhere",))),
        keys(cache, types=["PROCESS"]),
        keys(cache, query="another question"),
        keys(cache, active={**ACTIVE, "id": "g2"}),
        keys(cache, active={**ACTIVE, "digest": "other-model"}),
        keys(cache, row={**ROW, "chunkHash": "changed"}),
        keys(RetrievalCache(config(redis_namespace_version=2), AsyncMock())),
    ]:
        assert other.retrieval != base.retrieval and other.embedding != base.embedding
    different_threshold = keys(RetrievalCache(config(knowledge_dense_min_score=0.75), AsyncMock()))
    assert different_threshold.retrieval != base.retrieval
    assert different_threshold.embedding == base.embedding


def test_cache_switches_and_configuration_limits():
    assert config().company_cache_active
    assert not Settings(
        _env_file=None, redis_enabled=False, redis_url="redis://other-service"
    ).company_cache_active
    assert not config(knowledge_company_engine="shadow").company_cache_active
    for invalid in [
        {"redis_url": "redis://example.com:6379"},
        {"redis_url": "redis://localhost?retry_on_timeout=1"},
        {"cache_retrieval_ttl_seconds": 0},
        {"redis_cache_signing_key": "short"},
        {"redis_max_connections": 0},
        {"cache_max_value_bytes": 9999999},
    ]:
        with pytest.raises(ValidationError):
            config(**invalid)
    assert config(redis_url="rediss://example.com:6379/1").company_cache_active


@pytest.mark.asyncio
async def test_signed_rank_is_bounded_and_cannot_move_to_another_query(monkeypatch):
    client = AsyncMock()
    cache = RetrievalCache(config(), client)
    k = keys(cache)
    diag = dict(
        mode="HYBRID", cacheState="MISS", embeddingCacheState="BYPASS", keywordHitCount=1, vectorHitCount=1
    )
    ranked = [SearchHit("id1", "section", 0.02, "RRF")]
    visible = {"id1": ROW}
    await cache.store(k, ranked, visible, diag, None)
    raw = client.set.await_args.args[1]
    assert 300 <= client.set.await_args.kwargs["ex"] <= 330
    assert all(x.encode() not in raw for x in (QUERY, "secret text", "private.md"))
    client.getrange.return_value = raw
    assert await cache.ranking(k, visible, diag) == ranked
    assert await cache.ranking(k, {}, diag) is None
    assert await cache.ranking(k, {"id1": {**ROW, "versionId": "v2"}}, diag) is None
    assert await cache.ranking(keys(cache, query="different"), visible, diag) is None
    for invalid in (b"junk", raw[:-1] + b"!", b"x" * 262145):
        client.getrange.return_value = invalid
        assert await cache.ranking(k, visible, diag) is None
        assert diag["cacheState"] == "MISS"
    client.getrange.return_value = raw
    monkeypatch.setattr(
        "commerce_hub.modules.intelligence.retrieval.company.cache.time.time", lambda: 9999999999
    )
    assert await cache.ranking(k, visible, diag) is None


@pytest.mark.asyncio
async def test_explicit_fallbacks_empty_hits_and_invalid_vectors_are_never_reused():
    client = AsyncMock()
    cache = RetrievalCache(config(), client)
    k = keys(cache)
    diag = dict(cacheState="MISS", embeddingCacheState="MISS", keywordHitCount=1, vectorHitCount=0)
    await cache.store(k, [], {}, {**diag, "mode": "HYBRID"}, None)
    await cache.store(k, [SearchHit("id1", "section", 1, "BM25")], {}, {**diag, "mode": "BM25_ONLY"}, None)
    client.set.assert_not_awaited()
    for vector in [[1.0], [0.0] * 1024]:
        await cache._write(k.embedding, 86400, vector=vector)
        client.getrange.return_value = client.set.await_args.args[1]
        assert await cache.embedding(k, diag) is None
        assert diag["embeddingCacheState"] == "MISS"


@pytest.mark.asyncio
async def test_redis_timeouts_open_short_circuit_without_swallowing_cancel():
    client = AsyncMock()
    client.getrange.side_effect = ConnectionError("test only")
    cache = RetrievalCache(config(), client)
    diag = {}
    for _ in range(4):
        assert await cache.ranking(keys(cache), {}, diag) is None
        assert diag["cacheState"] == "BYPASS"
    assert client.getrange.await_count == 3
    cache.retry_after = 0
    client.getrange.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await cache.ranking(keys(cache), {}, diag)


@pytest.mark.asyncio
async def test_busy_lock_rechecks_once_and_never_deletes_another_owner():
    client = AsyncMock()
    client.set.return_value = None
    cache = RetrievalCache(config(redis_soft_lock_enabled=True), client)
    async with cache.refresh(keys(cache), {"cacheState": "MISS"}) as retry:
        assert retry
    client.eval.assert_not_awaited()
    client.set.return_value = True
    with pytest.raises(RuntimeError):
        async with cache.refresh(keys(cache), {"cacheState": "MISS"}) as retry:
            assert not retry
            raise RuntimeError("cancel refresh")
    assert client.eval.await_args.args[-1] == client.set.await_args.args[1]
