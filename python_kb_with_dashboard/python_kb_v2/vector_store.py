import logging
import os
import pickle
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

import faiss
import numpy as np
from openai import OpenAI


logger = logging.getLogger(__name__)

EMBED_MODEL = os.getenv("EMBED_MODEL", "text-embedding-3-small")
EMBED_DIM = int(os.getenv("EMBED_DIM", "1536"))
INDEX_FILE = os.getenv("INDEX_FILE", "index/faiss.index")
META_FILE = os.getenv("META_FILE", "index/metadata.pkl")


class VectorStore:
    def __init__(self, index_file: str = INDEX_FILE, meta_file: str = META_FILE):
        self.index_file = index_file
        self.meta_file = meta_file
        self.client = OpenAI()

        os.makedirs(os.path.dirname(index_file), exist_ok=True)
        self._init_empty()

    def _init_empty(self):
        self.index = faiss.IndexFlatIP(EMBED_DIM)
        self.metadata: List[Dict[str, Any]] = []

    def save(self):
        faiss.write_index(self.index, self.index_file)
        with open(self.meta_file, "wb") as f:
            pickle.dump(self.metadata, f)
        logger.info("[VectorStore] saved index with %s vectors", self.index.ntotal)

    def load(self) -> bool:
        if not (os.path.exists(self.index_file) and os.path.exists(self.meta_file)):
            return False
        self.index = faiss.read_index(self.index_file)
        with open(self.meta_file, "rb") as f:
            self.metadata = pickle.load(f)
        logger.info("[VectorStore] loaded index with %s vectors", self.index.ntotal)
        return True

    def embed_texts(self, texts: List[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, EMBED_DIM), dtype=np.float32)

        response = self.client.embeddings.create(
            model=EMBED_MODEL,
            input=texts,
        )
        vectors = np.array([item.embedding for item in response.data], dtype=np.float32)
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        norms = np.where(norms == 0, 1, norms)
        return vectors / norms

    def rebuild(self, records: List[Dict[str, Any]]):
        self._init_empty()
        if not records:
            self.save()
            return

        vectors = np.array([record["embedding"] for record in records], dtype=np.float32)
        self.index.add(vectors)
        self.metadata = [
            {
                "chunk_id": record["chunk_id"],
                "user_id": record["user_id"],
                "file_id": record["file_id"],
                "source": record["source"],
                "content": record["content"],
                "token_count": record.get("token_count", len(record["content"])),
                "has_table": bool(record.get("has_table")),
            }
            for record in records
        ]
        self.save()

    def _matrix(self) -> np.ndarray:
        if self.index.ntotal == 0:
            return np.zeros((0, EMBED_DIM), dtype=np.float32)
        return faiss.rev_swig_ptr(
            self.index.get_xb(),
            self.index.ntotal * EMBED_DIM,
        ).reshape(self.index.ntotal, EMBED_DIM)

    def search_by_vector(
        self,
        query_vector: Iterable[float],
        top_k: int,
        filter_fn: Optional[Callable[[Dict[str, Any]], bool]] = None,
        min_score: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        if self.index.ntotal == 0:
            return []

        q = np.asarray(list(query_vector), dtype=np.float32)
        if q.ndim != 1:
            q = q.reshape(-1)

        scores = self._matrix() @ q
        ranked_indices = np.argsort(scores)[::-1]

        results: List[Dict[str, Any]] = []
        for idx in ranked_indices:
            doc = self.metadata[int(idx)]
            if filter_fn and not filter_fn(doc):
                continue

            score = float(scores[int(idx)])
            if min_score is not None and score < min_score:
                continue

            result = dict(doc)
            result["score"] = score
            results.append(result)
            if len(results) >= top_k:
                break
        return results

    def search(
        self,
        query: str,
        top_k: int,
        filter_fn: Optional[Callable[[Dict[str, Any]], bool]] = None,
        min_score: Optional[float] = None,
        return_query_vector: bool = False,
    ):
        query_vector = self.embed_texts([query])[0]
        results = self.search_by_vector(
            query_vector=query_vector,
            top_k=top_k,
            filter_fn=filter_fn,
            min_score=min_score,
        )
        if return_query_vector:
            return results, query_vector
        return results

    def list_sources(self) -> Dict[Tuple[int, str], int]:
        counts: Dict[Tuple[int, str], int] = {}
        for item in self.metadata:
            key = (int(item["user_id"]), item["source"])
            counts[key] = counts.get(key, 0) + 1
        return counts

    @property
    def total(self) -> int:
        return int(self.index.ntotal)
