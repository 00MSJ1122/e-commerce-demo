"""One request, one visible corpus. Only ranked IDs cross the reader boundary."""

from llama_index.core.retrievers import BaseRetriever
from llama_index.core.schema import NodeWithScore, QueryBundle, TextNode

from commerce_hub.foundation.errors import HubError
from ..company.lexical import bm25, rrf, tokenize
from ..company.types import SearchHit


class ScopedCompanyRetriever(BaseRetriever):
    def __init__(self, visible, vector_hits, min_terms):
        super().__init__()
        self.visible = visible
        # None denotes an allowed service fallback. An empty list is a valid dense miss.
        self.vector_hits = vector_hits
        self.min_terms = min_terms
        self.keyword_count = 0

    def _retrieve(self, query_bundle: QueryBundle) -> list[NodeWithScore]:
        query = query_bundle.query_str
        texts = {key: row["indexText"] for key, row in self.visible.items()}
        keyword = bm25(query, texts)
        self.keyword_count = len(keyword)
        if self.vector_hits is None:
            terms = {term for term in tokenize(query) if len(term) >= 2}
            ranked = [
                hit
                for hit in keyword
                if len(terms.intersection(tokenize(texts[hit.chunk_id]))) >= self.min_terms
            ][:5]
        else:
            allowed = {v.chunk_id for v in self.vector_hits}
            if not allowed.issubset(texts):
                raise HubError("KNOWLEDGE_INDEX_MISMATCH", 409)
            ranked = rrf([hit for hit in keyword if hit.chunk_id in allowed], self.vector_hits)
        return [
            NodeWithScore(
                node=TextNode(id_=hit.chunk_id, text=self.visible[hit.chunk_id]["text"]),
                score=hit.score,
            )
            for hit in ranked
        ]

    def rank(self, query):
        return [
            SearchHit(
                node.node_id,
                self.visible[node.node_id]["id"],
                node.get_score(raise_error=True),
                "BM25" if self.vector_hits is None else "RRF",
            )
            for node in self.retrieve(query)
        ]
