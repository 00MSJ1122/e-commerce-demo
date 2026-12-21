import asyncio

import pytest

from commerce_hub.bootstrap.container import Container
from commerce_hub.foundation.errors import HubError
from commerce_hub.modules.intelligence.retrieval.company.hybrid import HybridDocumentReader
from tests.integration.test_assistant_documents import components, packet
from tests.integration.test_knowledge_hybrid import prepared
from tests.integration.test_unified_graph import rp_request


@pytest.mark.parametrize("degraded", [False, True])
def test_shared_candidates_preserve_order_and_cost(seeded, degraded):
    reader, baseline, embedding, vectors, calls = prepared(seeded)
    embedding.fail = degraded
    results = {}
    for engine in ("legacy", "shadow", "llama"):
        settings = baseline.settings.model_copy(update={"knowledge_company_engine": engine})
        hybrid = HybridDocumentReader(reader, settings, embedding, vectors)
        results[engine] = asyncio.run(hybrid.search(seeded.scope, "员工年假申请", ["HANDBOOK"]))
    assert len(calls) == (0 if degraded else 3)
    assert results["shadow"].diagnostics["shadowMatch"] is True
    assert results["legacy"].hits == results["llama"].hits == results["shadow"].hits
    assert results["legacy"].hits
    for key, value in results["legacy"].diagnostics.items():
        assert results["llama"].diagnostics[key] == value


def test_shadow_cannot_substitute_an_answer_or_leak_exception_data(seeded, monkeypatch):
    reader, baseline, embedding, vectors, calls = prepared(seeded)
    settings = baseline.settings.model_copy(update={"knowledge_company_engine": "shadow"})
    hybrid = HybridDocumentReader(reader, settings, embedding, vectors)

    def fail(*args):
        raise RuntimeError("do not publish internal details")

    monkeypatch.setattr(hybrid, "_llama_rank", fail)
    result = asyncio.run(hybrid.search(seeded.scope, "员工年假申请", ["HANDBOOK"]))
    assert len(calls) == 1 and result.hits
    assert result.diagnostics["shadowMatch"] is False
    assert result.diagnostics["shadowError"] == "RuntimeError"
    assert "internal details" not in str(result.diagnostics)


def test_sop_goes_to_review_but_not_numeric_evidence(seeded):
    publisher, _ = components(seeded)
    policy = packet(
        documentId="COMPANY-BUSINESS-POLICIES",
        documentType="POLICY",
        sourceKind="BUSINESS",
        markdown="## 采购\nB04-1 供应商准入。\nB04-2 补货建议须核对交期和在途。\n",
        sectionRoles={},
    )
    ref = publisher.publish(seeded.scope, policy)
    settings = seeded.settings.model_copy(update={"knowledge_llama_replenishment": True})
    container = Container(settings, seeded.db, seeded.store)
    aid = container.analyses.create(seeded.scope, rp_request(seeded), "rp-with-sop")["analysisId"]

    async def run():
        while await container.executor.execute():
            pass

    asyncio.run(run())
    view = container.analyses.result(seeded.scope, aid)
    assert view["state"] == "DEGRADED"
    assert {step["role"] for step in view["traceSummary"]} == {"A03", "A08"}
    (sop,) = [r for r in view["evidenceRefs"] if r["title"] == policy.document_id]
    assert "B04-2" in sop["locator"]
    assert all(sop["evidenceId"] not in m["evidenceIds"] for m in view["metrics"])
    assert next(m["value"] for m in view["metrics"] if m["metricCode"] == "RP_ORDER_QUANTITY") == "20"
    publisher.revoke(seeded.scope, ref["id"], "retire SOP")
    with pytest.raises(HubError, match="SOURCE_REVOKED"):
        container.analyses.result(seeded.scope, aid)


@pytest.mark.parametrize("restricted", [True, False])
def test_only_unrestricted_approved_sop_can_be_attached(seeded, restricted):
    publisher, _ = components(seeded)
    publisher.publish(
        seeded.scope,
        packet(
            documentId="COMPANY-BUSINESS-POLICIES",
            documentType="POLICY",
            sourceKind="BUSINESS",
            reviewStatus="APPROVED" if restricted else "DRAFT",
            markdown="## 采购\nB04-2 补货审批。",
            sectionRoles={"采购": ["HR"]} if restricted else {},
        ),
    )
    settings = seeded.settings.model_copy(update={"knowledge_llama_replenishment": True})
    container = Container(settings, seeded.db, seeded.store)
    ref = container.snapshots.freeze(rp_request(seeded), seeded.scope, settings.release_id)
    manifest = container.snapshots.read(ref, seeded.scope.to_wire())
    assert manifest["replenishmentSop"] is None
