#!/usr/bin/env python3
import argparse
import statistics
import time

from kb_manager import KnowledgeBaseManager
from retriever import BM25Index, Reranker, rrf_merge
from storage import Database
from vector_store import VectorStore


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--questions", default="Questions.txt")
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--agent-id", default="agent-demo-001")
    parser.add_argument("--api-key", default="test-api-key-001")
    parser.add_argument("--bm25-n", type=int, default=20)
    parser.add_argument("--dense-n", type=int, default=20)
    parser.add_argument("--rerank-n", type=int, default=30)
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--threshold", type=float, default=0.70)
    return parser.parse_args()


def load_questions(path: str):
    with open(path, encoding="utf-8") as f:
        return [line.strip() for line in f if line.strip() and not line.startswith("#")]


def main():
    args = parse_args()
    questions = load_questions(args.questions)

    db = Database()
    user_id = db.resolve_user_id(args.agent_id, args.api_key)
    store = VectorStore()
    kb_mgr = KnowledgeBaseManager(store=store, db=db)
    if not store.load() or store.total != db.count_chunks():
        kb_mgr.refresh_store()

    bm25 = BM25Index()
    bm25.rebuild(store.metadata)
    reranker = Reranker()
    try:
        reranker.load()
    except Exception:
        pass

    filter_fn = lambda doc: int(doc["user_id"]) == int(user_id)
    timings = []

    for query in questions:
        run_times = []
        for _ in range(args.runs):
            started = time.perf_counter()
            bm25_results = bm25.search(query, top_n=args.bm25_n, filter_fn=filter_fn)
            dense_results, query_vector = store.search(
                query,
                top_k=args.dense_n,
                filter_fn=filter_fn,
                min_score=args.threshold,
                return_query_vector=True,
            )
            for item in dense_results:
                item["similarity"] = item.pop("score", 0.0)
            merged = rrf_merge(bm25_results, dense_results)[: args.rerank_n]
            final = reranker.rerank(query, merged, top_k=args.top_k)
            run_times.append(time.perf_counter() - started)

        average = statistics.mean(run_times)
        timings.append(average)
        top_source = final[0]["source"] if final else "N/A"
        print(f"{query}\n  avg={average*1000:.1f}ms top1={top_source} query_dim={len(query_vector)}")

    print(f"\nquestions={len(questions)} avg_total={statistics.mean(timings)*1000:.1f}ms")


if __name__ == "__main__":
    main()
