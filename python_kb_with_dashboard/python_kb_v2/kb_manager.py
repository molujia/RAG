import hashlib
import logging
import os
from typing import Any, Dict, List

from chunker import chunk_markdown
from storage import BusinessError, Database
from vector_store import VectorStore


logger = logging.getLogger(__name__)

KB_DIR = os.getenv("KB_DIR", "knowledge_base")


class KnowledgeBaseManager:
    def __init__(self, store: VectorStore, db: Database):
        self.store = store
        self.db = db
        os.makedirs(KB_DIR, exist_ok=True)

    def refresh_store(self):
        records = self.db.fetch_all_chunks()
        self.store.rebuild(records)
        logger.info("[KB] refreshed vector store from sqlite, chunks=%s", self.store.total)

    def legacy_flat_markdown_files(self) -> List[str]:
        if not os.path.exists(KB_DIR):
            return []
        files = []
        for name in sorted(os.listdir(KB_DIR)):
            path = os.path.join(KB_DIR, name)
            if os.path.isfile(path) and name.endswith(".md"):
                files.append(path)
        return files

    def _user_dir(self, user_id: int) -> str:
        path = os.path.join(KB_DIR, f"user_{user_id}")
        os.makedirs(path, exist_ok=True)
        return path

    def _source_path(self, user_id: int, filename: str) -> str:
        return os.path.join(self._user_dir(user_id), filename)

    def _hash(self, content: str) -> str:
        return hashlib.sha256(content.encode("utf-8")).hexdigest()

    def add_content(self, user_id: int, filename: str, content: str) -> Dict[str, Any]:
        if not filename or not filename.endswith(".md"):
            raise BusinessError("only .md files are supported")
        if not content or not content.strip():
            raise BusinessError("content cannot be empty")

        chunks = chunk_markdown(content, source_file=filename)
        if not chunks:
            raise BusinessError("content produced no chunks")

        embeddings = self.store.embed_texts([chunk["content"] for chunk in chunks])
        result = self.db.upsert_file_chunks(
            user_id=user_id,
            filename=filename,
            file_hash=self._hash(content),
            chunk_payloads=chunks,
            embeddings=embeddings.tolist(),
        )

        with open(self._source_path(user_id, filename), "w", encoding="utf-8") as f:
            f.write(content)

        self.refresh_store()

        return {
            "success": True,
            "filename": filename,
            "fileId": result["file_id"],
            "chunkCount": result["chunk_count"],
            "totalVectors": self.store.total,
        }

    def ingest_file(self, user_id: int, filepath: str, filename: str) -> Dict[str, Any]:
        with open(filepath, encoding="utf-8") as f:
            content = f.read()
        return self.add_content(user_id=user_id, filename=filename, content=content)

    def delete_file(self, user_id: int, filename: str) -> Dict[str, Any]:
        result = self.db.delete_file(user_id=user_id, filename=filename)
        path = self._source_path(user_id, filename)
        if os.path.exists(path):
            os.remove(path)
        self.refresh_store()
        return {
            "success": True,
            "filename": filename,
            "deletedChunks": result["chunk_count"],
            "totalVectors": self.store.total,
        }

    def list_files(self, user_id: int) -> List[Dict[str, Any]]:
        files = self.db.list_files(user_id)
        for item in files:
            item["file_exists"] = os.path.exists(self._source_path(user_id, item["filename"]))
        return files

    def migrate_legacy_flat_files(self, user_id: int) -> int:
        migrated = 0
        for path in self.legacy_flat_markdown_files():
            filename = os.path.basename(path)
            self.ingest_file(user_id=user_id, filepath=path, filename=filename)
            migrated += 1
        return migrated
