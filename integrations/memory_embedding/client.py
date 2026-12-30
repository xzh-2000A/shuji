"""Local Ollama embedding client for the rebuildable semantic projection.

Wraps the Ollama ``/api/embed`` endpoint (bge-m3, 1024-dimensional spike, review
audit §5.7.9). The client only produces vectors; it never writes an authoritative
ledger. Upstream/network failures are raised explicitly, never faked.
"""
from __future__ import annotations

import json
import math
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Sequence

DEFAULT_BASE_URL = "http://127.0.0.1:11434"
DEFAULT_MODEL = "bge-m3"
EXPECTED_DIM = 1024


class EmbeddingError(RuntimeError):
    """Embedding upstream, response shape, or dimensionality failure."""


@dataclass(frozen=True)
class Embedding:
    vector: list[float]
    model: str
    dimension: int


def _coerce_vector(raw: object) -> list[float]:
    if not isinstance(raw, list) or not raw:
        raise EmbeddingError("embed_response:empty_vector")
    cleaned: list[float] = []
    for item in raw:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise EmbeddingError("embed_response:non_numeric")
        value = float(item)
        if not math.isfinite(value):
            raise EmbeddingError("embed_response:non_finite")
        cleaned.append(value)
    if len(cleaned) != EXPECTED_DIM:
        raise EmbeddingError(
            f"embed_response:dimension_{len(cleaned)}_expected_{EXPECTED_DIM}"
        )
    return cleaned


class OllamaEmbedder:
    """Thin synchronous client over the local Ollama HTTP API."""

    def __init__(
        self,
        base_url: str | None = None,
        model: str | None = None,
        timeout: float = 20.0,
    ) -> None:
        self.base_url = (
            base_url or os.environ.get("HUIJI_EMBEDDING_BASE_URL") or DEFAULT_BASE_URL
        ).rstrip("/")
        self.model = model or os.environ.get("HUIJI_EMBEDDING_MODEL") or DEFAULT_MODEL
        self.timeout = float(timeout)

    def embed(self, text: str) -> Embedding:
        if not isinstance(text, str) or not text.strip():
            raise EmbeddingError("empty_text")
        payload = json.dumps({"model": self.model, "input": text}).encode("utf-8")
        req = urllib.request.Request(
            self.base_url + "/api/embed",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                doc = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            raise EmbeddingError(f"embed_upstream:{exc}") from exc

        groups: Sequence[object] | None = doc.get("embeddings")
        if not groups:
            legacy = doc.get("embedding")
            if isinstance(legacy, list):
                groups = [legacy]
            else:
                raise EmbeddingError("embed_response:no_embedding")
        vector = _coerce_vector(groups[0])
        return Embedding(vector=vector, model=self.model, dimension=len(vector))
