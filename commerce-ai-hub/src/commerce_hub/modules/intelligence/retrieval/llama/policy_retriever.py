"""A09: keep original policy locators, guarantee evidence for each selected document."""

from llama_index.core.retrievers import BaseRetriever
from llama_index.core.schema import NodeWithScore, QueryBundle, TextNode

from commerce_hub.foundation.clock import digest
from commerce_hub.foundation.errors import HubError
from ..lexical_reader import tokens


class SelectedPolicyRetriever(BaseRetriever):
    def __init__(self, selected, chunks, limit):
        super().__init__()
        self.required = {ref["id"] for ref in selected}
        self.limit = min(limit, 8)
        self.rows = {}
        for row in chunks:
            key = digest([row["knowledgeId"], row["version"], row["chunkId"]])
            if key in self.rows or row["knowledgeId"] not in self.required:
                raise HubError("SOURCE_CHANGED", 409)
            self.rows[key] = row

    def _retrieve(self, query_bundle: QueryBundle) -> list[NodeWithScore]:
        query = tokens(query_bundle.query_str)
        ranked = []
        for key, row in self.rows.items():
            score = len(query & tokens(row["text"]))
            if score:
                ranked.append((-score, row["documentId"], row["chunkId"], key))
        ranked.sort()
        # Reserve the highest-scored match per required policy before filling spare places.
        best: dict[str, str] = {}
        for *_, key in ranked:
            best.setdefault(self.rows[key]["knowledgeId"], key)
        if not best or best.keys() != self.required or len(best) > self.limit:
            raise HubError("EVIDENCE_GAP", 409)
        keep = set(best.values())
        for *_, key in ranked:
            if len(keep) >= self.limit:
                break
            keep.add(key)
        return [
            NodeWithScore(node=TextNode(id_=key, text=self.rows[key]["text"]), score=-negative)
            for negative, _, _, key in ranked
            if key in keep
        ]

    def snippets(self, query):
        return [self.rows[node.node_id] for node in self.retrieve(query)]
