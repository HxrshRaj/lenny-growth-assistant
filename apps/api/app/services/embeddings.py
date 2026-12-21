"""
Shared embedding-model singleton, loaded once per process and reused by retrieval
(and mirrored by ingestion/embedder.py, which must produce the same vectors).

Two backends:
- "fastembed" (default): ONNX Runtime, no PyTorch. ~70 MB of model + runtime, so the
  API fits a 512 MB free instance. Default model BAAI/bge-small-en-v1.5 (384-dim).
  bge models expect a short instruction in front of *queries* (not passages);
  fastembed's query_embed adds it.
- "sentence-transformers": the original PyTorch path (all-MiniLM-L6-v2). Needs the
  optional requirements-extras.txt.

Vectors from different models are not comparable: after changing EMBEDDING_MODEL,
re-run ingestion. /health reports the model the index was built with.
"""
from functools import lru_cache

from app.config import get_settings


@lru_cache
def get_embedder():
    settings = get_settings()
    if settings.embedding_backend == "sentence-transformers":
        from sentence_transformers import SentenceTransformer

        return SentenceTransformer(settings.embedding_model)
    from fastembed import TextEmbedding

    return TextEmbedding(model_name=settings.embedding_model, cache_dir=settings.embedding_cache_dir or None)


def embed_query(text: str) -> list[float]:
    model = get_embedder()
    if get_settings().embedding_backend == "sentence-transformers":
        vec = model.encode([text], normalize_embeddings=True)[0]
    else:
        vec = next(iter(model.query_embed([text])))
    return [float(x) for x in vec]
