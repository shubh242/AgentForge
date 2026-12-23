"""Persistent semantic retrieval for Markdown runbooks.

Operational facts remain in service MCP tools. This module is intentionally
limited to stable, human-authored guidance such as runbooks and postmortems.
"""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
from dotenv import load_dotenv


load_dotenv()


def chunk_markdown(text: str, *, max_characters: int = 1_600, overlap: int = 200) -> list[str]:
    """Split readable Markdown into bounded, overlapping retrieval passages."""
    clean = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not clean:
        return []
    blocks = [block.strip() for block in re.split(r"\n(?=#{1,3}\s)", clean) if block.strip()]
    chunks: list[str] = []
    current = ""
    for block in blocks:
        candidate = f"{current}\n\n{block}".strip() if current else block
        if len(candidate) <= max_characters:
            current = candidate
            continue
        if current:
            chunks.append(current)
        while len(block) > max_characters:
            chunks.append(block[:max_characters])
            block = block[max_characters - overlap :]
        current = block
    if current:
        chunks.append(current)
    return chunks


class RunbookSearch:
    """Indexes local Markdown runbooks in Qdrant using Gemini embeddings."""

    def __init__(self) -> None:
        self.directory = Path(os.environ.get("RUNBOOKS_DIRECTORY", "knowledge/runbooks"))
        self.path = os.environ.get("RUNBOOK_QDRANT_PATH", ".data/qdrant-runbooks")
        self.collection = os.environ.get("RUNBOOK_COLLECTION", "agentforge_runbooks")
        self.model = os.environ.get("RUNBOOK_EMBEDDING_MODEL", "gemini-embedding-001")
        self.dimensions = int(os.environ.get("RUNBOOK_EMBEDDING_DIMENSIONS", "768"))

    def _client(self) -> Any:
        try:
            from qdrant_client import QdrantClient
        except ImportError as error:
            raise RuntimeError("Runbook retrieval requires qdrant-client. Install project dependencies, then run scripts/index_runbooks.py.") from error
        return QdrantClient(path=self.path)

    def _api_key(self) -> str:
        key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if not key:
            raise RuntimeError("Runbook retrieval requires GEMINI_API_KEY or GOOGLE_API_KEY for embeddings.")
        return key

    async def _embed(self, text: str, task_type: str) -> list[float]:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:embedContent"
        payload = {
            "model": f"models/{self.model}",
            "content": {"parts": [{"text": text}]},
            "taskType": task_type,
            "outputDimensionality": self.dimensions,
        }
        async with httpx.AsyncClient() as client:
            response = await client.post(url, params={"key": self._api_key()}, json=payload, timeout=30.0)
        if response.status_code != 200:
            raise RuntimeError(f"Gemini embedding request failed: {response.status_code} {response.text}")
        values = response.json().get("embedding", {}).get("values", [])
        if len(values) != self.dimensions:
            raise RuntimeError(f"Gemini returned {len(values)} embedding dimensions; expected {self.dimensions}.")
        return values

    def _documents(self) -> list[tuple[Path, int, str]]:
        if not self.directory.is_dir():
            raise RuntimeError(f"Runbook directory does not exist: {self.directory}")
        documents: list[tuple[Path, int, str]] = []
        for path in sorted(self.directory.rglob("*.md")):
            for index, chunk in enumerate(chunk_markdown(path.read_text(encoding="utf-8"))):
                documents.append((path, index, chunk))
        if not documents:
            raise RuntimeError(f"No Markdown runbooks found in {self.directory}")
        return documents

    @staticmethod
    def _point_id(source: Path, index: int, content: str) -> str:
        digest = hashlib.sha256(f"{source}:{index}:{content}".encode()).digest()[:16]
        return str(UUID(bytes=digest))

    async def index(self, *, recreate: bool = False) -> dict[str, int]:
        """Embed local runbooks and upsert them into the persistent Qdrant index."""
        from qdrant_client.models import Distance, PointStruct, VectorParams

        # Fail before opening or mutating a local collection when credentials
        # are missing.
        self._api_key()
        client = self._client()
        exists = client.collection_exists(self.collection)
        if recreate and exists:
            client.delete_collection(self.collection)
            exists = False
        if not exists:
            client.create_collection(self.collection, vectors_config=VectorParams(size=self.dimensions, distance=Distance.COSINE))
        points = []
        for path, index, content in self._documents():
            vector = await self._embed(content, "RETRIEVAL_DOCUMENT")
            points.append(PointStruct(
                id=self._point_id(path, index, content),
                vector=vector,
                payload={"source": str(path), "title": path.stem.replace("-", " "), "chunk": index, "content": content},
            ))
        client.upsert(collection_name=self.collection, points=points, wait=True)
        return {"documents": len({path for path, _, _ in self._documents()}), "chunks": len(points)}

    async def search(self, query: str, *, limit: int = 4) -> list[dict[str, Any]]:
        if not query.strip():
            raise ValueError("query is required")
        if not 1 <= limit <= 10:
            raise ValueError("limit must be between 1 and 10")
        client = self._client()
        if not client.collection_exists(self.collection):
            raise RuntimeError("Runbook index is not initialized. Run: python scripts/index_runbooks.py")
        vector = await self._embed(query, "RETRIEVAL_QUERY")
        results = client.query_points(collection_name=self.collection, query=vector, limit=limit).points
        return [
            {"source": point.payload["source"], "title": point.payload["title"], "chunk": point.payload["chunk"], "content": point.payload["content"], "score": round(point.score, 4)}
            for point in results
        ]
