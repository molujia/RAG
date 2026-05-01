import concurrent.futures
import logging
import os
import re
import time
from typing import Any, Callable, Dict, List, Optional

import numpy as np
from rank_bm25 import BM25Okapi


logger = logging.getLogger(__name__)

BM25_TOP_N = int(os.getenv("BM25_TOP_N", "20"))
DENSE_TOP_N = int(os.getenv("DENSE_TOP_N", "20"))
RRF_K = int(os.getenv("RRF_K", "60"))
RERANK_TOP_N = int(os.getenv("RERANK_TOP_N", "30"))
FINAL_TOP_K = int(os.getenv("FINAL_TOP_K", "5"))
ENABLE_RERANKER = os.getenv("ENABLE_RERANKER", "false").lower() == "true"
RERANKER_MODEL = os.getenv("RERANKER_MODEL", "BAAI/bge-reranker-v2-m3")


def _tokenize(text: str) -> List[str]:
    return re.findall(r"[a-zA-Z0-9\u4e00-\u9fff]+", text.lower())


class BM25Index:
    def __init__(self):
        self._bm25: Optional[BM25Okapi] = None
        self._docs: List[Dict[str, Any]] = []

    def rebuild(self, metadata: List[Dict[str, Any]]):
        self._docs = list(metadata)
        if not metadata:
            self._bm25 = None
            return
        corpus = [_tokenize(doc.get("content", "")) for doc in metadata]
        self._bm25 = BM25Okapi(corpus)
        logger.info("[BM25] rebuilt index with %s docs", len(metadata))

    def search(
        self,
        query: str,
        top_n: int,
        filter_fn: Optional[Callable[[Dict[str, Any]], bool]] = None,
    ) -> List[Dict[str, Any]]:
        if self._bm25 is None or not self._docs:
            return []

        tokens = _tokenize(query)
        scores = self._bm25.get_scores(tokens)
        ranked_indices = np.argsort(scores)[::-1]

        results: List[Dict[str, Any]] = []
        for idx in ranked_indices:
            doc = self._docs[int(idx)]
            if filter_fn and not filter_fn(doc):
                continue

            score = float(scores[int(idx)])
            if score <= 0:
                continue

            result = dict(doc)
            result["bm25_score"] = score
            results.append(result)
            if len(results) >= top_n:
                break
        return results


def rrf_merge(
    bm25_results: List[Dict[str, Any]],
    dense_results: List[Dict[str, Any]],
    k: int = RRF_K,
) -> List[Dict[str, Any]]:
    scores: Dict[str, float] = {}
    merged: Dict[str, Dict[str, Any]] = {}

    for rank, doc in enumerate(bm25_results):
        key = str(doc["chunk_id"])
        scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank)
        merged[key] = dict(doc)

    for rank, doc in enumerate(dense_results):
        key = str(doc["chunk_id"])
        scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank)
        if key in merged:
            merged[key].update(doc)
        else:
            merged[key] = dict(doc)

    ranked = sorted(
        merged.values(),
        key=lambda doc: scores[str(doc["chunk_id"])],
        reverse=True,
    )
    for doc in ranked:
        doc["rrf_score"] = scores[str(doc["chunk_id"])]
    return ranked


def _extract_keywords(query: str) -> List[str]:
    stopwords = {
        "what", "is", "the", "of", "a", "an", "are", "how", "many", "does", "do",
        "which", "where", "when", "who", "why", "and", "or", "in", "on", "at",
        "to", "for", "with", "have", "has", "its", "it", "this", "that", "there",
        "number", "part", "no", "tell", "me", "give", "show", "list", "find", "get",
    }
    return [token for token in _tokenize(query) if token not in stopwords and len(token) > 1]


def _is_separator(line: str) -> bool:
    return bool(re.match(r"^\|[-| :]+\|$", line.strip()))


def filter_table_rows(content: str, query: str) -> str:
    keywords = _extract_keywords(query)
    if not keywords:
        return content

    lines = content.split("\n")
    output: List[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if not (line.strip().startswith("|") and line.strip().endswith("|")):
            output.append(line)
            i += 1
            continue

        header = line
        separator = None
        rows: List[str] = []
        i += 1
        while i < len(lines):
            current = lines[i]
            if not (current.strip().startswith("|") and current.strip().endswith("|")):
                break
            if _is_separator(current):
                separator = current
            else:
                rows.append(current)
            i += 1

        matched = [row for row in rows if any(keyword in row.lower() for keyword in keywords)]
        output.append(header)
        if separator:
            output.append(separator)
        output.extend(matched or rows)

    return "\n".join(output).strip() or content


def apply_content_filter(results: List[Dict[str, Any]], query: str) -> List[Dict[str, Any]]:
    filtered = []
    for doc in results:
        item = dict(doc)
        if item.get("has_table"):
            item["content"] = filter_table_rows(item["content"], query)
        filtered.append(item)
    return filtered


class Reranker:
    def __init__(self, model_name: str = RERANKER_MODEL):
        self.model_name = model_name
        self._model = None

    @property
    def enabled(self) -> bool:
        return self._model is not None

    def load(self):
        if not ENABLE_RERANKER or self._model is not None:
            return
        from sentence_transformers import CrossEncoder

        logger.info("[Reranker] loading %s", self.model_name)
        self._model = CrossEncoder(self.model_name, max_length=512)

    def rerank(
        self,
        query: str,
        candidates: List[Dict[str, Any]],
        top_k: int,
    ) -> List[Dict[str, Any]]:
        if self._model is None:
            return candidates[:top_k]
        pairs = [[query, doc["content"]] for doc in candidates]
        scores = self._model.predict(pairs)
        for doc, score in zip(candidates, scores):
            doc["rerank_score"] = float(score)
        ranked = sorted(candidates, key=lambda item: item["rerank_score"], reverse=True)
        return ranked[:top_k]


class HybridRetriever:
    def __init__(self, vector_store):
        self.store = vector_store
        self.bm25 = BM25Index()
        self.reranker = Reranker()
        if ENABLE_RERANKER:
            try:
                self.reranker.load()
            except Exception as exc:
                logger.warning("[Reranker] failed to load, fallback to dense only: %s", exc)

    def rebuild_bm25(self):
        self.bm25.rebuild(self.store.metadata)

    def search(
        self,
        query: str,
        user_id: int,
        threshold: float,
        bm25_top_n: int = BM25_TOP_N,
        dense_top_n: int = DENSE_TOP_N,
        rerank_top_n: int = RERANK_TOP_N,
        final_top_k: int = FINAL_TOP_K,
        timeout_s: float = 15.0,
        return_n: int = 5,
    ) -> Dict[str, Any]:
        filter_fn = lambda doc: int(doc["user_id"]) == int(user_id)
        started = time.perf_counter()

        bm25_results = self.bm25.search(query, top_n=bm25_top_n, filter_fn=filter_fn)
        query_vector = self.store.embed_texts([query])[0]

        dense_results = self.store.search_by_vector(
            query_vector=query_vector,
            top_k=dense_top_n,
            filter_fn=filter_fn,
            min_score=threshold,
        )
        for doc in dense_results:
            doc["similarity"] = float(doc.pop("score", 0.0))

        candidates = rrf_merge(bm25_results, dense_results)[:rerank_top_n]
        candidates = [doc for doc in candidates if doc.get("similarity", -1.0) >= threshold]

        stage = "dense"
        final_results = candidates[:return_n]

        if self.reranker.enabled and candidates:
            remaining = timeout_s - (time.perf_counter() - started)
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(self.reranker.rerank, query, candidates, final_top_k)
                try:
                    final_results = future.result(timeout=max(remaining, 0.1))[:return_n]
                    stage = "rerank"
                except concurrent.futures.TimeoutError:
                    logger.warning("[Pipeline] reranker timeout, fallback to dense results")

        final_results = apply_content_filter(final_results, query)

        return {
            "query_vector": query_vector,
            "results": final_results,
            "stage": stage,
            "elapsed": time.perf_counter() - started,
        }
