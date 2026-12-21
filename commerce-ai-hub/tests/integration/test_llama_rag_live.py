"""Opt-in reproducible comparison. Uses the test DB and a new, disposable Milvus collection."""

import asyncio
import json
import os
import statistics
import time
import uuid
from datetime import timedelta

import httpx
import pytest

from commerce_hub.bootstrap.settings import ROOT
from commerce_hub.entrypoints.documents import load_packet
from commerce_hub.foundation.clock import iso, utcnow
from commerce_hub.modules.intelligence.retrieval.company.catalog import DOCUMENT_TYPES
from commerce_hub.modules.intelligence.retrieval.company.embedding import OllamaEmbedding
from commerce_hub.modules.intelligence.retrieval.company.evaluation import summarize
from commerce_hub.modules.intelligence.retrieval.company.hybrid import HybridDocumentReader
from commerce_hub.modules.intelligence.retrieval.company.indexer import KnowledgeIndexer
from commerce_hub.modules.intelligence.retrieval.company.milvus import MilvusVectors
from tests.integration.test_assistant_documents import components

pytestmark = pytest.mark.skipif(os.environ.get("KNOWLEDGE_LIVE_TESTS") != "1", reason="local services")


def test_company_corpus_shadow_parity(seeded):
    publisher, reader = components(seeded)
    docs = ROOT / "docs/company-knowledge"
    # Only the disposable fixture changes the validity window. No production publication.
    now = utcnow()
    for item in json.loads((docs / "catalog.json").read_text(encoding="utf-8")):
        packet = load_packet(docs / item["packet"]).model_copy(
            update={
                "effective_from": iso(now - timedelta(days=1)),
                "supersedes": [],
                "effective_until": iso(now + timedelta(days=1)),
                "verified_until": iso(now + timedelta(days=1)),
            }
        )
        publisher.publish(seeded.scope, packet)

    name = "commerce_hub_company_kb_test_" + uuid.uuid4().hex
    settings = seeded.settings.model_copy(
        update={
            "knowledge_milvus_collection": name,
            "knowledge_llama_ingestion": True,
            "knowledge_company_engine": "shadow",
            "knowledge_retrieval_mode": "HYBRID",
        }
    )
    embedding = OllamaEmbedding(settings)
    vectors = MilvusVectors(settings)
    indexer = KnowledgeIndexer(seeded.db, seeded.store, settings, embedding, vectors)
    hybrid = HybridDocumentReader(reader, settings, embedding, vectors)
    cases = json.loads((ROOT / "evals/company_knowledge_holdout_v2.json").read_text(encoding="utf-8"))

    async def run():
        async with httpx.AsyncClient(
            base_url=settings.knowledge_milvus_url, trust_env=False, timeout=30
        ) as raw:
            original = (await raw.post("/v2/vectordb/collections/list", json={})).json()["data"]
            assert name not in original
            try:
                state = await indexer.build(seeded.scope)
                assert state["state"] == "ACTIVE"
                timings, rows, compared = [], [], 0
                for case in cases:
                    start = time.monotonic()
                    result = await hybrid.search(seeded.scope, case["query"], DOCUMENT_TYPES)
                    timings.append(time.monotonic() - start)
                    diag = result.diagnostics
                    if diag["degradedReason"] == "QUESTION_REQUIRES_OTHER_SOURCE":
                        assert not result.hits and case["expectedDocumentId"] is None
                    else:
                        assert diag["mode"] == "HYBRID" and diag["shadowMatch"], case["id"]
                        compared += 1
                    rows.append({**case, "hits": result.hits})
                metrics = summarize(rows)
                assert compared >= metrics["positiveCount"]
                print(
                    json.dumps(
                        {
                            **metrics,
                            "compared": compared,
                            "chunks": state["chunkCount"],
                            "p95Ms": round(
                                statistics.quantiles(timings, n=20, method="inclusive")[18] * 1000
                            ),
                        }
                    )
                )
                if os.environ.get("KNOWLEDGE_REDIS_TEST_URL"):
                    from pydantic import SecretStr

                    config = settings.model_copy(update={
                        "knowledge_company_engine": "llama", "redis_enabled": True,
                        "retrieval_cache_enabled": True, "redis_soft_lock_enabled": True,
                        "redis_url": SecretStr(os.environ["KNOWLEDGE_REDIS_TEST_URL"]),
                    })
                    cached = HybridDocumentReader(reader, config, embedding, vectors)
                    try:
                        for row in rows:
                            if row["id"] not in {"V24", "V26", "V28"}:
                                continue
                            start = time.monotonic()
                            first = await cached.search(seeded.scope, row["query"], DOCUMENT_TYPES)
                            split = time.monotonic()
                            repeat = await cached.search(seeded.scope, row["query"], DOCUMENT_TYPES)
                            end = time.monotonic()
                            assert first.hits and first.hits == repeat.hits == row["hits"]
                            assert first.diagnostics["cacheState"] == "MISS"
                            assert repeat.diagnostics["cacheState"] == "HIT"
                            assert repeat.diagnostics["embeddingCalls"] == 0
                            print(row["id"], "miss/hit ms", round((split-start)*1000), round((end-split)*1000))
                    finally:
                        await cached.aclose()
            finally:
                after = (await raw.post("/v2/vectordb/collections/list", json={})).json()["data"]
                if name in after:
                    resp = await raw.post("/v2/vectordb/collections/drop", json={"collectionName": name})
                    assert resp.json()["code"] == 0

    asyncio.run(run())
