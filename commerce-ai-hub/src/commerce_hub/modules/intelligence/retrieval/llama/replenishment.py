"""Freeze one reviewed SOP for A03. Re-resolve it on every evidence read."""

import re

from llama_index.core.retrievers import BaseRetriever
from llama_index.core.schema import NodeWithScore, QueryBundle, TextNode

from commerce_hub.contracts.identity import AuthorizedScope
from commerce_hub.foundation.clock import digest
from commerce_hub.foundation.errors import HubError
from ..document_reader import DocumentReader

DOCUMENT = "COMPANY-BUSINESS-POLICIES"
CLAUSE = "B04-2"
# The approved source uses numbered paragraphs. Never take a neighbouring clause.
PARAGRAPH = re.compile(r"^([HOB]\d{2}-\d+) [\s\S]*?(?=^[HOB]\d{2}-\d+ |^#|\Z)", re.MULTILINE)


class ClauseRetriever(BaseRetriever):
    """Numbered SOPs need an exact article, including any continuation lines."""

    def __init__(self, sections):
        super().__init__()
        self.sections = sections

    def _retrieve(self, query_bundle: QueryBundle) -> list[NodeWithScore]:
        matches = []
        for section_id, text in self.sections.items():
            for match in PARAGRAPH.finditer(text):
                if match[1] == query_bundle.query_str:
                    node = TextNode(
                        id_=digest([section_id, match.start()]),
                        text=match.group().rstrip(),
                        metadata={"section": section_id},
                    )
                    matches.append(NodeWithScore(node=node, score=1.0))
        return matches


def _current(db, store, wire, session):
    scope = AuthorizedScope(
        wire["actorId"],
        wire["tenantId"],
        wire["environment"],
        tuple(wire["storeIds"]),
        wire["authorizationEpoch"],
    )
    reader = DocumentReader(db, store)
    sections = {}
    origins = {}
    for version, section, conflict in reader._visible(session, scope, ["POLICY"]):
        # Reports can be reviewed by a different actor. Only attach company-wide material.
        if (
            version.document_id != DOCUMENT
            or conflict
            or version.review_status != "APPROVED"
            or version.source_kind != "BUSINESS"
            or version.required_roles
            or section.required_roles
        ):
            continue
        sections[section.id] = reader._hit(version, section, conflict)["text"]
        origins[section.id] = (version, section)
    matches = ClauseRetriever(sections).retrieve(CLAUSE)
    if len(matches) != 1:
        return None, None
    node = matches[0].node
    version, section = origins[node.metadata["section"]]
    body = node.text.encode()
    if len(node.text) > 4000:
        return None, None
    return {
        "kind": "KNOWLEDGE",
        "sourceSystem": "COMPANY_SOP",
        "sourceId": DOCUMENT,
        "sourceVersion": version.version,
        "contentHash": digest(body),
        "locator": f"{section.locator} · {CLAUSE}",
    }, body


def freeze_sop(db, store, scope, session):
    ref, _ = _current(db, store, scope, session)
    return ref


def resolve_sop(db, store, manifest, source, session):
    if manifest["request"]["scenario"] != "REPLENISHMENT" or manifest.get("replenishmentSop") != source:
        raise HubError("SNAPSHOT_MEMBER_REQUIRED", 403)
    current, body = _current(db, store, manifest["scope"], session)
    if current != source:
        raise HubError(
            "SOURCE_REVOKED" if current is None else "SOURCE_CHANGED", 403 if current is None else 409
        )
    return body
