import asyncio

import pytest

from commerce_hub.foundation.errors import HubError
from commerce_hub.modules.intelligence.retrieval.company.types import SearchHit
from commerce_hub.modules.intelligence.retrieval.llama.company_retriever import ScopedCompanyRetriever
from commerce_hub.modules.intelligence.retrieval.llama.pipeline import embed_batch
from commerce_hub.modules.intelligence.retrieval.llama.policy_retriever import SelectedPolicyRetriever


def test_pipeline_preserves_exact_inputs_without_metadata_or_default_models():
    class Client:
        async def embed(self, texts):
            assert texts == ["  B04-2\n补货\n", "年假"]
            return [[1.0, 0.0], [0.0, 1.0]]

    rows = [
        {"chunk_id": "k1", "index_text": "  B04-2\n补货\n", "roles": ["HR"]},
        {"chunk_id": "k2", "index_text": "年假"},
    ]
    assert asyncio.run(embed_batch(Client(), rows)) == [[1, 0], [0, 1]]


def test_embedding_batch_must_account_for_every_registered_id():
    class ShortResponse:
        async def embed(self, texts):
            return []

    with pytest.raises(HubError, match="KNOWLEDGE_EMBEDDING_INVALID"):
        asyncio.run(embed_batch(ShortResponse(), [{"chunk_id": "one", "index_text": "制度"}]))


def test_default_configuration_preserves_legacy_paths(monkeypatch):
    from types import SimpleNamespace

    from commerce_hub.bootstrap.settings import Settings
    from commerce_hub.entrypoints.api.health import capabilities

    for name in Settings.model_fields:
        if name.startswith("knowledge_"):
            monkeypatch.delenv(name.upper(), raising=False)
    settings = Settings(_env_file=None, provider_mode="replay")
    assert settings.knowledge_retrieval_mode == "LEXICAL"
    assert settings.knowledge_company_engine == "legacy"
    assert capabilities(SimpleNamespace(settings=settings))["companyKnowledge"]["llamaIndex"] == {
        "companyEngine": "inactive",
        "ingestion": False,
        "policy": False,
        "replenishment": False,
    }


def test_dense_miss_is_distinct_from_failure_and_unauthorized_ids_are_blocked():
    visible = {
        key: {"id": key, "text": text, "indexText": text}
        for key, text in [("a", "员工年假申请"), ("b", "带薪休息")]
    }
    assert not ScopedCompanyRetriever(visible, [], 2).rank("员工年假申请")
    fallback = ScopedCompanyRetriever(visible, None, 2).rank("员工年假申请")
    assert [hit.chunk_id for hit in fallback] == ["a"]
    vector = [SearchHit("b", "b", 0.8, "DENSE")]
    assert [hit.chunk_id for hit in ScopedCompanyRetriever(visible, vector, 2).rank("员工年假申请")] == ["b"]
    with pytest.raises(HubError, match="KNOWLEDGE_INDEX_MISMATCH"):
        ScopedCompanyRetriever({}, vector, 2).rank("员工年假申请")


def test_clause_keeps_continuations_and_excludes_neighbours():
    from commerce_hub.modules.intelligence.retrieval.llama.replenishment import ClauseRetriever

    retriever = ClauseRetriever({"01": "B04-1 准入\nB04-2 检查交期\n例外需要复核\nB04-3 付款"})
    (hit,) = retriever.retrieve("B04-2")
    assert hit.node.text == "B04-2 检查交期\n例外需要复核"


def test_policy_coverage_and_stable_local_chunk_ids():
    selected = [{"id": "a"}, {"id": "b"}]
    chunks = [
        {"knowledgeId": doc, "documentId": doc, "version": "1", "chunkId": str(i), "text": text}
        for doc, i, text in [("a", 1, "退货条件"), ("a", 2, "退货条件"), ("b", 1, "退货")]
    ]
    result = SelectedPolicyRetriever(selected, chunks, 2).snippets("退货条件")
    assert result == [chunks[0], chunks[2]]
    with pytest.raises(HubError, match="EVIDENCE_GAP"):
        SelectedPolicyRetriever(selected, chunks, 2).snippets("条件")
    with pytest.raises(HubError, match="EVIDENCE_GAP"):
        SelectedPolicyRetriever(selected, chunks, 1).snippets("退货")
