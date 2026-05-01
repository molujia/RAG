#!/usr/bin/env python3
import logging
import os
import sys

from dotenv import load_dotenv

from kb_manager import KnowledgeBaseManager
from storage import Database
from vector_store import VectorStore


load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


def collect_md_files(targets):
    files = []
    if not targets:
        targets = ["knowledge_base"]

    for target in targets:
        if os.path.isdir(target):
            for filename in sorted(os.listdir(target)):
                if filename.endswith(".md"):
                    files.append((os.path.join(target, filename), filename))
        elif os.path.isfile(target) and target.endswith(".md"):
            files.append((target, os.path.basename(target)))
        else:
            logger.warning("skip unsupported target: %s", target)
    return files


def main():
    agent_id = os.getenv("INGEST_AGENT_ID", os.getenv("DEFAULT_AGENT_ID", "agent-demo-001"))
    api_key = os.getenv("INGEST_API_KEY", os.getenv("DEFAULT_API_KEY", "test-api-key-001"))

    db = Database()
    user_id = db.resolve_user_id(agent_id, api_key)
    store = VectorStore()
    kb_mgr = KnowledgeBaseManager(store=store, db=db)

    targets = collect_md_files(sys.argv[1:])
    if not targets:
        logger.warning("no markdown files found")
        return

    total_chunks = 0
    for filepath, filename in targets:
        logger.info("ingest %s", filename)
        result = kb_mgr.ingest_file(user_id=user_id, filepath=filepath, filename=filename)
        total_chunks += result["chunkCount"]
        logger.info("  fileId=%s chunks=%s", result["fileId"], result["chunkCount"])

    logger.info("done, ingested chunks=%s total_vectors=%s", total_chunks, store.total)


if __name__ == "__main__":
    main()
