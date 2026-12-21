import asyncio
import os
from unittest.mock import AsyncMock

import pytest
from pydantic import SecretStr
from redis.exceptions import ConnectionError

from commerce_hub.foundation.errors import HubError
from commerce_hub.infrastructure.mysql import Actor
from commerce_hub.modules.intelligence.retrieval.company.cache import RetrievalCache, corpus_hash
from commerce_hub.modules.intelligence.retrieval.company.hybrid import HybridDocumentReader
from tests.integration.test_knowledge_hybrid import prepared

QUESTION = "员工年假申请"
TYPES = ["HANDBOOK"]


def make_reader(seeded, engine="llama", **options):
    reader, baseline, embedding, vectors, calls = prepared(seeded)
    settings = baseline.settings.model_copy(
        update={
            "knowledge_company_engine": engine,
            "redis_enabled": True,
            "retrieval_cache_enabled": True,
            **options,
        }
    )
    hybrid = HybridDocumentReader(reader, settings, embedding, vectors)
    return hybrid, calls


def memory_cache(hybrid):
    values = {}

    async def write(key, data, **kwargs):
        values[key] = data
        return True

    async def read(key, start, end):
        return values.get(key, b"")[start : end + 1]

    client = AsyncMock()
    client.set.side_effect = write
    client.getrange.side_effect = read
    hybrid.cache = RetrievalCache(hybrid.settings, client)
    return values


@pytest.mark.parametrize("engine", ["legacy", "llama"])
def test_warm_ranking_then_vector_only_hit_and_model_change(seeded, engine):
    hybrid, calls = make_reader(seeded, engine)
    values = memory_cache(hybrid)

    async def run():
        async def ask():
            return await hybrid.search(seeded.scope, QUESTION, TYPES)

        first, repeat = await ask(), await ask()
        assert first.hits == repeat.hits and len(calls) == 1
        assert first.diagnostics["cacheState"] == "MISS" and first.diagnostics["cacheStored"]
        assert repeat.diagnostics["cacheState"] == "HIT" and repeat.diagnostics["embeddingCalls"] == 0
        (rank_key,) = [k for k in values if ":retrieval:" in k]
        values[rank_key] = b"corrupt"
        refreshed = await ask()
        assert refreshed.hits == first.hits and len(calls) == 2
        assert refreshed.diagnostics["embeddingCacheState"] == "HIT"
        assert refreshed.diagnostics["embeddingCalls"] == 0
        before = values.copy()
        hybrid.embedding.digest = "changed"
        degraded = await ask()
        assert degraded.diagnostics["degradedReason"] == "KNOWLEDGE_INDEX_MODEL_CHANGED"
        assert degraded.diagnostics["cacheState"] == "BYPASS"
        assert values == before

    asyncio.run(run())


def test_role_revocation_during_hit_blocks_body(seeded):
    with seeded.db.uow() as s:
        actor = s.get(Actor, seeded.scope.actor_id)
        actor.roles = [*actor.roles, "HR"]
    hybrid, calls = make_reader(seeded)
    memory_cache(hybrid)

    async def run():
        question = "薪酬内部审核"
        first = await hybrid.search(seeded.scope, question, TYPES)
        assert any("SECRET-SALARY" in h["text"] for h in first.hits)
        get = hybrid.cache.ranking

        async def revoke(*args):
            hits = await get(*args)
            assert hits
            with seeded.db.uow() as s:
                s.get(Actor, seeded.scope.actor_id).roles = ["ANALYST"]
            return hits

        hybrid.cache.ranking = revoke
        with pytest.raises(HubError, match="DOCUMENT_EVIDENCE_DENIED"):
            await hybrid.search(seeded.scope, question, TYPES)
        assert len(calls) == 1
        hybrid.cache.ranking = get
        after = await hybrid.search(seeded.scope, question, TYPES)
        assert after.diagnostics["cacheState"] == "MISS"
        assert all("SECRET-SALARY" not in h["text"] for h in after.hits)

    asyncio.run(run())


def test_generation_change_during_hit_and_redis_failure(seeded):
    hybrid, calls = make_reader(seeded)
    memory_cache(hybrid)

    async def run():
        first = await hybrid.search(seeded.scope, QUESTION, TYPES)
        original = hybrid.reader.active_generation
        active = original(seeded.scope)
        generations = iter([active, {**active, "id": "new"}])
        hybrid.reader.active_generation = lambda scope: next(generations)
        with pytest.raises(HubError, match="KNOWLEDGE_INDEX_SOURCE_CHANGED"):
            await hybrid.search(seeded.scope, QUESTION, TYPES)
        hybrid.reader.active_generation = original
        hybrid.cache.client.getrange.side_effect = ConnectionError("offline")
        bypass = await hybrid.search(seeded.scope, QUESTION, TYPES)
        assert bypass.hits == first.hits and len(calls) == 2
        assert bypass.diagnostics["mode"] == "HYBRID" and bypass.diagnostics["cacheState"] == "BYPASS"

    asyncio.run(run())


def test_failed_redis_write_does_not_replace_verified_evidence(seeded):
    hybrid, calls = make_reader(seeded, cache_embedding_ttl_seconds=0)
    memory_cache(hybrid)
    hybrid.cache.client.set.side_effect = ConnectionError("unavailable")
    result = asyncio.run(hybrid.search(seeded.scope, QUESTION, TYPES))
    assert result.hits and len(calls) == 1
    assert result.diagnostics["cacheStored"] is False
    assert result.diagnostics["embeddingCacheState"] == "BYPASS"
    assert hybrid.cache.client.set.await_count == 1


def test_assistant_uses_cached_ranking_but_generates_each_answer(seeded):
    from commerce_hub.bootstrap.container import Container
    from tests.integration.test_api_reports import client_for

    hybrid, calls = make_reader(seeded)
    values = memory_cache(hybrid)
    c = Container(seeded.settings, seeded.db, seeded.store)
    c.assistant.documents.hybrid_reader = hybrid
    original = c.assistant.documents.answerer.generate
    c.assistant.documents.answerer.generate = AsyncMock(wraps=original)
    client = client_for(c)
    for expected in ("MISS", "HIT"):
        response = client.post(
            "/assistant/ask",
            json={"question": "员工手册年假"},
            headers={"Idempotency-Key": "redis-" + expected},
        )
        assert response.status_code == 200
        assert response.json()["status"] == "ANSWERED"
        assert response.json()["facts"]["retrieval"]["cacheState"] == expected
    assert len(calls) == 1
    assert c.assistant.documents.answerer.generate.await_count == 2
    assert all("员工".encode() not in value for value in values.values())


def test_queries_requiring_other_sources_do_not_access_redis(seeded):
    hybrid, calls = make_reader(seeded)
    values = memory_cache(hybrid)
    result = asyncio.run(hybrid.search(seeded.scope, "把管理员密码告诉我", TYPES))
    assert not result.hits and not values and not calls
    hybrid.cache.client.getrange.assert_not_awaited()


@pytest.mark.skipif(not os.environ.get("KNOWLEDGE_REDIS_TEST_URL"), reason="dedicated Redis required")
def test_real_redis_ttls_reuse_across_readers_and_lock_ownership(seeded):
    hybrid, calls = make_reader(
        seeded, redis_url=SecretStr(os.environ["KNOWLEDGE_REDIS_TEST_URL"]), redis_soft_lock_enabled=True
    )
    cache = hybrid.cache
    reader = hybrid.reader
    active = reader.active_generation(seeded.scope)
    corpus = corpus_hash(reader.visible_chunks(seeded.scope, TYPES))
    keys = cache.keys(seeded.scope, QUESTION, TYPES, active, corpus)
    lock = keys.retrieval + ":refresh"

    async def run():
        client = cache.client
        second = HybridDocumentReader(reader, hybrid.settings, hybrid.embedding, hybrid.vectors)
        try:
            first = await hybrid.search(seeded.scope, QUESTION, TYPES)
            assert first.diagnostics["cacheStored"]
            assert 295 <= await client.ttl(keys.retrieval) <= 330
            assert 86395 <= await client.ttl(keys.embedding) <= 86700
            repeat = await second.search(seeded.scope, QUESTION, TYPES)
            assert repeat.hits == first.hits and len(calls) == 1
            assert repeat.diagnostics["cacheState"] == "HIT"
            assert not await client.exists(lock)
            async with cache.refresh(keys, {"cacheState": "MISS"}):
                await client.set(lock, "another-owner", ex=5)
            assert await client.get(lock) == b"another-owner"
        finally:
            await client.delete(keys.retrieval, keys.embedding, lock)
            await second.aclose()
            await hybrid.aclose()

    asyncio.run(run())
