"""Ingestion-side twin of apps/api/app/services/embeddings.py. Both must produce the
same vectors, so keep the backend/model logic identical."""
import os


class Embedder:
    def __init__(self, backend: str | None = None, model: str | None = None):
        self.backend = backend or os.environ.get("EMBEDDING_BACKEND", "fastembed")
        self.model_name = model or os.environ.get("EMBEDDING_MODEL", "BAAI/bge-small-en-v1.5")
        print(f"[ingest] loading {self.backend} model '{self.model_name}' (first run downloads it)...")
        if self.backend == "sentence-transformers":
            from sentence_transformers import SentenceTransformer

            self._model = SentenceTransformer(self.model_name)
        elif self.backend == "fastembed":
            from fastembed import TextEmbedding

            self._model = TextEmbedding(model_name=self.model_name)
        else:
            raise ValueError(f"unknown EMBEDDING_BACKEND {self.backend!r}")

    def passages(self, texts: list[str]) -> list[list[float]]:
        if self.backend == "sentence-transformers":
            vecs = self._model.encode(texts, show_progress_bar=False, normalize_embeddings=True)
        else:
            vecs = list(self._model.passage_embed(texts, batch_size=64))
        return [list(map(float, v)) for v in vecs]
