import logging
import threading
import time
from typing import Any, Dict, List

import numpy as np

from storage import Database


logger = logging.getLogger(__name__)


class StatisticsService:
    def __init__(
        self,
        db: Database,
        cluster_count: int = 10,
        samples_per_cluster: int = 5,
        min_samples: int = 20,
    ):
        self.db = db
        self.cluster_count = max(1, cluster_count)
        self.samples_per_cluster = max(1, samples_per_cluster)
        self.min_samples = max(1, min_samples)

    def generate_report(self, scope_type: str, scope_id: str, days: int) -> Dict[str, Any]:
        stats = self.db.fetch_query_stats(scope_type=scope_type, scope_id=scope_id, days=days)
        samples = self.db.fetch_miss_questions(scope_type=scope_type, scope_id=scope_id, days=days)

        if len(samples) < self.min_samples:
            return {
                "scopeType": scope_type.upper(),
                "scopeId": scope_id,
                "sampleCount": len(samples),
                "clusterCount": 0,
                "missRateNumerator": stats["miss"],
                "missRateDenominator": stats["total"],
                "missRate": 0.0 if stats["total"] == 0 else stats["miss"] / stats["total"],
                "clusters": [],
            }

        vectors = np.array([sample["embedding"] for sample in samples], dtype=np.float32)
        labels, centroids = self._kmeans(vectors, min(self.cluster_count, len(samples)))

        groups: List[Dict[str, Any]] = []
        for cluster_id in range(len(centroids)):
            members = [samples[i] for i in range(len(samples)) if labels[i] == cluster_id]
            if not members:
                continue
            groups.append(
                {
                    "clusterId": cluster_id,
                    "size": len(members),
                    "hitCountInCluster": 0,
                    "sampleQuestions": [item["question"] for item in members[: self.samples_per_cluster]],
                    "centroidSummary": None,
                }
            )

        groups.sort(key=lambda item: item["size"], reverse=True)

        return {
            "scopeType": scope_type.upper(),
            "scopeId": scope_id,
            "sampleCount": len(samples),
            "clusterCount": len(groups),
            "missRateNumerator": stats["miss"],
            "missRateDenominator": stats["total"],
            "missRate": 0.0 if stats["total"] == 0 else stats["miss"] / stats["total"],
            "clusters": groups,
        }

    def _kmeans(self, vectors: np.ndarray, k: int, max_iter: int = 50):
        rng = np.random.default_rng(42)
        centroids = np.empty((k, vectors.shape[1]), dtype=np.float32)
        centroids[0] = vectors[rng.integers(len(vectors))]

        closest_dist_sq = np.sum((vectors - centroids[0]) ** 2, axis=1)
        for i in range(1, k):
            total = float(closest_dist_sq.sum())
            if total <= 1e-12:
                centroids[i] = vectors[rng.integers(len(vectors))]
                continue
            probs = closest_dist_sq / total
            centroids[i] = vectors[rng.choice(len(vectors), p=probs)]
            dist_sq = np.sum((vectors - centroids[i]) ** 2, axis=1)
            closest_dist_sq = np.minimum(closest_dist_sq, dist_sq)

        labels = np.zeros(len(vectors), dtype=np.int32)
        for _ in range(max_iter):
            distances = np.sum((vectors[:, None, :] - centroids[None, :, :]) ** 2, axis=2)
            new_labels = np.argmin(distances, axis=1)
            if np.array_equal(labels, new_labels):
                break
            labels = new_labels

            for idx in range(k):
                members = vectors[labels == idx]
                if len(members) == 0:
                    centroids[idx] = vectors[rng.integers(len(vectors))]
                else:
                    centroids[idx] = members.mean(axis=0)

        return labels.tolist(), centroids


class CleanupScheduler:
    def __init__(self, db: Database, retain_days: int, interval_seconds: int = 86400):
        self.db = db
        self.retain_days = retain_days
        self.interval_seconds = interval_seconds
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def start(self):
        self._thread.start()

    def _loop(self):
        while True:
            try:
                deleted = self.db.cleanup_expired_miss_questions(self.retain_days)
                logger.info(
                    "[Cleanup] removed %s expired miss questions older than %s days",
                    deleted,
                    self.retain_days,
                )
            except Exception as exc:
                logger.warning("[Cleanup] cleanup failed: %s", exc)
            time.sleep(self.interval_seconds)
