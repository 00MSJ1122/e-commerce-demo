"""Offline Listing contract and API tests, including independent actor sessions."""

from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from commerce_hub.entrypoints.api.auth import error_response
from commerce_hub.entrypoints.api.routers.listing import build_listing_router
from commerce_hub.foundation.errors import HubError
from commerce_hub.foundation.identity import AuthService, hash_password
from commerce_hub.infrastructure.listing_models import ListingCall, ListingDraft, ListingRevision
from commerce_hub.infrastructure.mysql import Actor, AuthSession, Database

URL = "/api/v1/listing/drafts"


@pytest.fixture
def product():
    target = dict(storeId="SA", platform="shop", site="US", category="Storage", language="en")
    return dict(
        target=target,
        productVersion="p3",
        spu="Boxes",
        sku="Blue01",
        variant={"color": "Blue"},
        sourceLanguage="en",
        brandRestrictions=["Guaranteed"],
        policyRestrictions=["lifetime"],
        policyVersion="a09-2",
        rules=dict(
            target=target.copy(),
            source="catalog",
            version="r4",
            required=["description", "bullets"],
            requiredAttributes=["size", "material"],
            enums={"color": ["Blue", "Red"]},
            forbidden=["best"],
        ),
        evidence=[
            dict(
                id=k,
                sku="Blue01",
                kind=kind,
                value=v,
                version="1",
                source="spec/" + k,
                authorization="license" if kind in ("claim", "image") else None,
                attribute=k if kind == "attribute" else None,
            )
            for k, kind, v in [
                ("n", "name", "Organizer"),
                ("color", "attribute", "Blue"),
                ("material", "attribute", "Cotton"),
                ("size", "attribute", "20 cm"),
                ("c", "claim", "Foldable"),
                ("photo", "image", "front.jpg"),
                ("word", "keyword", "box"),
                ("review", "voc", "Waterproof certified"),
            ]
        ],
    )


@pytest.fixture
def env():
    db = Database.__new__(Database)
    db.engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    db.sessions = sessionmaker(db.engine, expire_on_commit=False)
    for model in (Actor, AuthSession, ListingDraft, ListingRevision, ListingCall):
        model.__table__.create(db.engine)
    origin = "http://testserver"
    settings = SimpleNamespace(
        provider_mode="replay",
        allowed_origin=origin,
        model_max_output_tokens=1600,
        cost_cap=Decimal("0.5"),
        model_id="test",
    )
    c = SimpleNamespace(settings=settings, db=db, auth=AuthService(db))
    app = FastAPI()
    app.include_router(build_listing_router(c))
    app.add_exception_handler(HubError, lambda _, err: error_response(err))
    password = "test-session"
    hashed = hash_password(password)

    def client(name, roles, store="SA"):
        with db.uow() as s:
            s.add(
                Actor(
                    id=name,
                    username=name,
                    roles=roles,
                    tenant_id="T",
                    environment="sandbox",
                    store_ids=[store],
                    password_hash=hashed,
                )
            )
        login = c.auth.login(name, password)
        return TestClient(
            app,
            headers={"Origin": origin, "X-CSRF-Token": login.csrf_token, "Idempotency-Key": "create"},
            cookies={"hub_session": login.token},
        )

    c.user = client("user", ["ANALYST", "APPROVER"])
    c.boss = client("boss", ["APPROVER"])
    c.other = client("other", ["ANALYST"], "SB")
    yield c
    db.engine.dispose()


def ref(draft):
    return {"version": draft["version"], "contentHash": draft["contentHash"]}


def test_new_and_scope(env, product):
    d = env.user.post(URL, json=product).json()
    assert d["state"] == "VALIDATED" and d["publication"] == "PUBLISH_UNAVAILABLE"
    assert d["content"]["keywords"] == ["box"] and "Waterproof" not in str(d["content"])
    assert d["validation"]["imageEvidenceIds"] == ["photo"]
    assert {c["evidenceId"] for c in d["validation"]["claimEvidenceMap"]} == {
        "n",
        "color",
        "material",
        "size",
        "c",
        "word",
    }
    assert env.user.post(URL, json=product).json()["id"] == d["id"]
    assert env.user.post(URL, json={**product, "productVersion": "p4"}).status_code == 409
    assert env.other.get(URL + "/" + d["id"]).status_code == 404
    assert env.other.post(URL, json=product).status_code == 403
    assert env.boss.post(URL, json=product).status_code == 403
    assert env.user.post(URL, json=product, headers={"X-CSRF-Token": "x"}).status_code == 403


def test_missing_proof_wrong_sku_and_rules(env, product):
    items = product["evidence"]
    items[2]["source"] = None
    items[3]["sku"] = "Red01"
    items[4]["authorization"] = None
    items[5]["authorization"] = None
    product["rules"]["target"]["site"] = "DE"
    product["mode"] = "UPDATE"
    d = env.user.post(URL, json=product).json()
    assert d["state"] == "DRAFT"
    assert d["content"]["attributes"] == {"color": "Blue"}
    assert "Foldable" not in str(d["content"])
    assert not d["validation"]["imageEvidenceIds"]
    assert {
        "PROOF_MISSING",
        "WRONG_SKU",
        "AUTHORIZATION_MISSING",
        "RULES_UNVERIFIED",
        "SOURCE_VERSION_REQUIRED",
    } <= {i["code"] for i in d["validation"]["issues"]}
    assert env.user.post(URL + "/" + d["id"] + "/review", json=ref(d)).status_code == 409


def test_localization_and_limits(env, product):
    product["target"]["language"] = "zh-CN"
    product["rules"].update(target=product["target"], maxLength={"title": 3})
    for e, phrase in zip(
        product["evidence"], ["收纳盒", "蓝色", "棉", "20 mm", "可折叠", "front.jpg", "收纳"]
    ):
        e["localized"] = {"zh-CN": phrase}
    report = env.user.post("/api/v1/listing/validate", json=product).json()
    assert {i["code"] for i in report["issues"]} >= {"MAX_LENGTH", "ENUM", "NUMBER_OR_UNIT_CHANGED"}
    product["evidence"][3]["localized"]["zh-CN"] = "20 cm"
    product["rules"].update(maxLength={"title": 60}, enums={"color": ["蓝色"]})
    d = env.user.post(URL, json=product).json()
    assert d["state"] == "VALIDATED" and d["content"]["title"].startswith("收纳盒")
    assert "20 cm" in d["content"]["description"]


def test_revision_locks_review_approval_and_stale_writes(env, product):
    product.update(
        mode="UPDATE",
        original=dict(
            sku=product["sku"], target=product["target"], version="live1", content={"title": "Previous"}
        ),
    )
    d = env.user.post(URL, json=product).json()
    assert d["changes"]["title"]["old"] == "Previous"
    path = URL + "/" + d["id"]
    assert env.user.post(path + "/review", json=ref(d)).json()["review"]["role"] == "A08"
    approval = {**ref(d), "decision": "APPROVE"}
    assert env.user.post(path + "/approval", json=approval).status_code == 403
    assert env.boss.post(path + "/approval", json=approval).json()["approvalValid"]
    edit = {**ref(d), "changes": {"title": "Organizer · Blue"}, "lockedFields": ["title"]}
    updated = env.user.post(path + "/revisions", json=edit).json()
    assert updated["version"] == 2 and list(updated["changes"]) == ["title"]
    assert not updated["approvalValid"] and not updated["review"] and not updated["approval"]
    assert env.boss.post(path + "/approval", json=approval).status_code == 409
    assert env.user.post(path + "/revisions", json=edit).status_code == 409
    assert env.user.post(path + "/revisions", json={**ref(updated), "rewrite": ["title"]}).status_code == 409
    old = env.user.get(path + "?version=1").json()
    assert old["state"] == "SUPERSEDED" and not old["approvalValid"] and old["approval"]["actorId"] == "boss"
    bad = env.user.post(
        path + "/revisions", json={**ref(updated), "changes": {"description": "Guaranteed lifetime best"}}
    ).json()
    assert bad["state"] == "DRAFT" and len(bad["validation"]["issues"]) == 4
    fixed = env.user.post(path + "/revisions", json={**ref(bad), "rewrite": ["description"]}).json()
    assert fixed["state"] == "VALIDATED" and fixed["content"] == updated["content"]
    assert env.user.get(path + "?compareTo=2").json()["changes"] == {}


class Gateway:
    pricing_ref = "test"

    def prepare_classifier(self, messages, tokens):
        return Decimal("0.01")

    def classifier_model_verified(self, wire):
        return True

    async def classify_json(self, messages, tokens):
        if "A08" in messages[0]["content"] or "独立审校" in messages[0]["content"]:
            result = {"decision": "REJECT", "issues": ["不适用"], "summary": "需补充说明"}
        else:
            result = dict(title=["n"], bullets=["c"], description=["n", "size"], keywords=["word"])
        return {
            "knownCost": "0.001",
            "envelope": {"output": result},
            "usage": {"inputTokens": 50, "outputTokens": 20},
        }


def test_independent_rejection(env, product):
    env.settings.provider_mode = "real-model"
    env.gateway = Gateway()
    d = env.user.post(URL, json=product).json()
    path = URL + "/" + d["id"]
    assert d["content"]["title"] == "Organizer"
    report = env.user.post(path + "/review", json=ref(d)).json()
    assert report["state"] == "DRAFT" and report["review"]["issues"] == ["不适用"]
    assert env.boss.post(path + "/approval", json={**ref(d), "decision": "APPROVE"}).status_code == 409
    with env.db.uow() as s:
        assert {r.role for r in s.scalars(select(ListingCall).where(ListingCall.state == "SUCCEEDED"))} == {
            "ADS_OPERATIONS",
            "A08",
        }


@pytest.mark.parametrize("size, state", [("20 cm", "VALIDATED"), ("20 mm", "DRAFT")])
def test_translation_is_scoped_and_checked(env, product, size, state):
    class Translator(Gateway):
        async def classify_json(self, messages, tokens):
            response = await super().classify_json(messages, tokens)
            response["envelope"]["output"]["translations"] = {
                "n": "收纳盒",
                "color": "蓝色",
                "material": "棉",
                "size": size,
                "c": "可折叠",
                "word": "收纳",
            }
            return response

    product["target"]["language"] = "zh-CN"
    product["rules"].update(target=product["target"], enums={"color": ["蓝色"]})
    env.settings.provider_mode = "real-model"
    env.gateway = Translator()
    d = env.user.post(URL, json=product).json()
    assert d["state"] == state
    assert "20 mm" not in str(d["content"])
    claim = d["validation"]["claimEvidenceMap"][0]
    assert claim["original"] == "Organizer" and claim["modelTranslated"]
    saved = env.user.post(
        URL + "/" + d["id"] + "/revisions", json={**ref(d), "lockedFields": ["title"]}
    ).json()
    assert saved["state"] == state and saved["content"] == d["content"]


def test_retargeting_and_invalid_model_output(env, product):
    class BadGateway(Gateway):
        async def classify_json(self, messages, tokens):
            response = await super().classify_json(messages, tokens)
            response["envelope"]["output"]["title"] = ["review"]
            return response

    env.settings.provider_mode = "real-model"
    env.gateway = BadGateway()
    assert env.user.post(URL, json=product).json()["error"]["code"] == "LISTING_INVALID_CITATION"
    assert env.user.post(URL, json=product).json()["state"] == "GENERATION_FAILED"
    product["target"]["site"] = "JP"
    draft = env.user.post(URL, json=product, headers={"Idempotency-Key": "different"}).json()
    assert draft["state"] == "DRAFT" and not draft["approvalValid"]
