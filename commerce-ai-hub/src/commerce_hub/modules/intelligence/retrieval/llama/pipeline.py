"""Transform the exact registered index text. KnowledgeIndexer owns persistence."""

from collections.abc import Sequence
from typing import Any

from llama_index.core.ingestion import IngestionPipeline
from llama_index.core.schema import BaseNode, TextNode, TransformComponent

from commerce_hub.foundation.errors import HubError


class ProjectEmbeddingTransform(TransformComponent):
    client: Any

    def __call__(self, nodes: Sequence[BaseNode], **kwargs):
        raise NotImplementedError("Use IngestionPipeline.arun with the async embedding client")

    async def acall(self, nodes: Sequence[BaseNode], **kwargs):
        texts = []
        for node in nodes:
            if not isinstance(node, TextNode):
                raise HubError("KNOWLEDGE_EMBEDDING_INPUT", 400)
            texts.append(node.text)
        vectors = await self.client.embed(texts)
        if len(vectors) != len(nodes):
            raise HubError("KNOWLEDGE_EMBEDDING_INVALID", 502)
        for node, vector in zip(nodes, vectors, strict=True):
            node.embedding = vector
        return nodes


async def embed_batch(client, batch):
    nodes = [TextNode(id_=row["chunk_id"], text=row["index_text"]) for row in batch]
    pipeline = IngestionPipeline(
        transformations=[ProjectEmbeddingTransform(client=client)], disable_cache=True
    )
    encoded = await pipeline.arun(nodes=nodes)
    if [node.node_id for node in encoded] != [row["chunk_id"] for row in batch]:
        raise HubError("KNOWLEDGE_INDEX_MISMATCH", 409)
    return [node.get_embedding() for node in encoded]
