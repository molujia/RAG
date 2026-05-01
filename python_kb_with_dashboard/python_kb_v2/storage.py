"""
SQLite 持久化层。

新增于本版本：
  - request_logs 表：记录每一次 HTTP 请求的入参/响应/耗时，供 Dashboard 展示。
  - get_recent_request_logs / clear_request_logs：Dashboard 检索接口使用。

其它 schema 与原版完全兼容。
"""

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional


DB_PATH = os.getenv("RAG_DB_PATH", "index/rag_kb.sqlite")


class AuthError(Exception):
    pass


class BusinessError(Exception):
    pass


class Database:
    def __init__(self, db_path: str = DB_PATH):
        self.db_path = db_path
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self._init_db()
        self._seed_demo_agent()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        return conn

    @contextmanager
    def transaction(self):
        conn = self.connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self):
        with self.transaction() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );

                CREATE TABLE IF NOT EXISTS agents (
                    id TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    name TEXT,
                    api_key TEXT,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_agents_user_id ON agents(user_id);

                CREATE TABLE IF NOT EXISTS knowledge_files (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    filename TEXT NOT NULL,
                    file_hash TEXT,
                    chunk_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(user_id, filename),
                    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_kfiles_user_id ON knowledge_files(user_id);

                CREATE TABLE IF NOT EXISTS chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    file_id INTEGER NOT NULL,
                    source TEXT NOT NULL,
                    content TEXT NOT NULL,
                    token_count INTEGER NOT NULL DEFAULT 0,
                    has_table INTEGER NOT NULL DEFAULT 0,
                    embedding TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,
                    FOREIGN KEY(file_id) REFERENCES knowledge_files(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_chunks_user_id ON chunks(user_id);
                CREATE INDEX IF NOT EXISTS idx_chunks_file_id ON chunks(file_id);

                CREATE TABLE IF NOT EXISTS miss_questions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    agent_id TEXT NOT NULL,
                    question TEXT NOT NULL,
                    embedding TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_miss_user_id ON miss_questions(user_id);
                CREATE INDEX IF NOT EXISTS idx_miss_agent_id ON miss_questions(agent_id);
                CREATE INDEX IF NOT EXISTS idx_miss_created_at ON miss_questions(created_at);

                CREATE TABLE IF NOT EXISTS query_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    agent_id TEXT NOT NULL,
                    question TEXT NOT NULL,
                    hit INTEGER NOT NULL,
                    result_count INTEGER NOT NULL DEFAULT 0,
                    elapsed_ms INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE INDEX IF NOT EXISTS idx_qlogs_user_agent
                    ON query_logs(user_id, agent_id, created_at);

                CREATE TABLE IF NOT EXISTS statistics_switch (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope_type TEXT NOT NULL,
                    scope_id TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 0,
                    enabled_at TEXT,
                    UNIQUE(scope_type, scope_id)
                );

                -- 新增：请求级日志（供 Dashboard 实时展示和回溯）
                CREATE TABLE IF NOT EXISTS request_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    request_id TEXT NOT NULL,
                    server_port INTEGER,
                    method TEXT NOT NULL,
                    path TEXT NOT NULL,
                    agent_id TEXT,
                    user_id INTEGER,
                    status_code INTEGER NOT NULL DEFAULT 0,
                    elapsed_ms INTEGER NOT NULL DEFAULT 0,
                    request_body TEXT,
                    response_body TEXT,
                    error TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE INDEX IF NOT EXISTS idx_reqlog_created ON request_logs(created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_reqlog_path    ON request_logs(path);
                CREATE INDEX IF NOT EXISTS idx_reqlog_agent   ON request_logs(agent_id);
                """
            )

    def _seed_demo_agent(self):
        username = os.getenv("DEFAULT_USERNAME", "demo_user")
        agent_id = os.getenv("DEFAULT_AGENT_ID", "agent-demo-001")
        agent_name = os.getenv("DEFAULT_AGENT_NAME", "Demo Agent")
        api_key = os.getenv("DEFAULT_API_KEY", "test-api-key-001")

        with self.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO users(username) VALUES (?)",
                (username,),
            )
            user_row = conn.execute(
                "SELECT id FROM users WHERE username = ?",
                (username,),
            ).fetchone()
            if user_row is None:
                raise RuntimeError("failed to create default user")

            conn.execute(
                """
                INSERT OR IGNORE INTO agents(id, user_id, name, api_key, enabled)
                VALUES (?, ?, ?, ?, 1)
                """,
                (agent_id, user_row["id"], agent_name, api_key),
            )

    # ────────────────── 鉴权 ──────────────────

    def resolve_user_id(self, agent_id: str, api_key: Optional[str]) -> int:
        if not agent_id:
            raise AuthError("agentId is required")

        with self.connect() as conn:
            row = conn.execute(
                "SELECT user_id, api_key, enabled FROM agents WHERE id = ?",
                (agent_id,),
            ).fetchone()

        if row is None:
            raise AuthError(f"unknown agentId: {agent_id}")
        if not bool(row["enabled"]):
            raise AuthError(f"agent disabled: {agent_id}")
        saved_api_key = row["api_key"]
        if saved_api_key and saved_api_key != api_key:
            raise AuthError("apiKey mismatch")
        return int(row["user_id"])

    def get_user_id_for_scope(self, scope_type: str, scope_id: str) -> int:
        scope_type = (scope_type or "").upper()
        if scope_type == "USER":
            try:
                return int(scope_id)
            except (TypeError, ValueError) as exc:
                raise BusinessError("scopeId must be an integer when scopeType=USER") from exc
        if scope_type == "AGENT":
            with self.connect() as conn:
                row = conn.execute(
                    "SELECT user_id FROM agents WHERE id = ?",
                    (scope_id,),
                ).fetchone()
            if row is None:
                raise BusinessError(f"unknown agentId: {scope_id}")
            return int(row["user_id"])
        raise BusinessError("scopeType must be USER or AGENT")

    # ────────────────── 知识库写入 / 删除 / 列表 ──────────────────

    def upsert_file_chunks(
        self,
        user_id: int,
        filename: str,
        file_hash: str,
        chunk_payloads: List[Dict[str, Any]],
        embeddings: Iterable[Iterable[float]],
    ) -> Dict[str, Any]:
        with self.transaction() as conn:
            existing = conn.execute(
                "SELECT id FROM knowledge_files WHERE user_id = ? AND filename = ?",
                (user_id, filename),
            ).fetchone()
            if existing is not None:
                conn.execute("DELETE FROM knowledge_files WHERE id = ?", (existing["id"],))

            cur = conn.execute(
                """
                INSERT INTO knowledge_files(user_id, filename, file_hash, chunk_count)
                VALUES (?, ?, ?, ?)
                """,
                (user_id, filename, file_hash, len(chunk_payloads)),
            )
            file_id = int(cur.lastrowid)

            chunk_count = 0
            for payload, embedding in zip(chunk_payloads, embeddings):
                conn.execute(
                    """
                    INSERT INTO chunks(
                        user_id, file_id, source, content, token_count, has_table, embedding
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        user_id,
                        file_id,
                        filename,
                        payload["content"],
                        int(payload.get("token_count", len(payload["content"]))),
                        1 if payload.get("has_table") else 0,
                        json.dumps(list(embedding), ensure_ascii=False),
                    ),
                )
                chunk_count += 1

        return {
            "file_id": file_id,
            "filename": filename,
            "chunk_count": chunk_count,
        }

    def import_legacy_chunks(
        self,
        user_id: int,
        records: List[Dict[str, Any]],
    ) -> int:
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for record in records:
            grouped.setdefault(record["source"], []).append(record)

        imported = 0
        with self.transaction() as conn:
            for filename, items in grouped.items():
                conn.execute(
                    "DELETE FROM knowledge_files WHERE user_id = ? AND filename = ?",
                    (user_id, filename),
                )
                cur = conn.execute(
                    """
                    INSERT INTO knowledge_files(user_id, filename, file_hash, chunk_count)
                    VALUES (?, ?, ?, ?)
                    """,
                    (user_id, filename, None, len(items)),
                )
                file_id = int(cur.lastrowid)
                for item in items:
                    conn.execute(
                        """
                        INSERT INTO chunks(
                            user_id, file_id, source, content, token_count, has_table, embedding
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            user_id,
                            file_id,
                            filename,
                            item["content"],
                            int(item.get("token_count", len(item["content"]))),
                            1 if item.get("has_table") else 0,
                            json.dumps(list(item["embedding"]), ensure_ascii=False),
                        ),
                    )
                    imported += 1
        return imported

    def delete_file(self, user_id: int, filename: str) -> Dict[str, Any]:
        with self.transaction() as conn:
            row = conn.execute(
                """
                SELECT id, chunk_count
                FROM knowledge_files
                WHERE user_id = ? AND filename = ?
                """,
                (user_id, filename),
            ).fetchone()
            if row is None:
                raise BusinessError(f"file not found: {filename}")
            conn.execute("DELETE FROM knowledge_files WHERE id = ?", (row["id"],))

        return {
            "file_id": int(row["id"]),
            "filename": filename,
            "chunk_count": int(row["chunk_count"]),
        }

    def list_files(self, user_id: int) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT id, filename, file_hash, chunk_count, created_at
                FROM knowledge_files
                WHERE user_id = ?
                ORDER BY filename
                """,
                (user_id,),
            ).fetchall()

        return [
            {
                "file_id": int(row["id"]),
                "filename": row["filename"],
                "file_hash": row["file_hash"],
                "chunks": int(row["chunk_count"]),
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def fetch_all_chunks(self) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT id, user_id, file_id, source, content, token_count, has_table, embedding
                FROM chunks
                ORDER BY id
                """
            ).fetchall()

        return [
            {
                "chunk_id": int(row["id"]),
                "user_id": int(row["user_id"]),
                "file_id": int(row["file_id"]),
                "source": row["source"],
                "content": row["content"],
                "token_count": int(row["token_count"]),
                "has_table": bool(row["has_table"]),
                "embedding": json.loads(row["embedding"]),
            }
            for row in rows
        ]

    def count_chunks(self) -> int:
        with self.connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS c FROM chunks").fetchone()
        return int(row["c"])

    def count_files(self) -> int:
        with self.connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS c FROM knowledge_files").fetchone()
        return int(row["c"])

    def count_agents(self) -> int:
        with self.connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS c FROM agents").fetchone()
        return int(row["c"])

    def list_agents(self) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT a.id, a.user_id, a.name, a.enabled, a.created_at,
                       u.username
                FROM agents a
                LEFT JOIN users u ON u.id = a.user_id
                ORDER BY a.created_at
                """
            ).fetchall()
        return [
            {
                "agent_id": row["id"],
                "user_id": int(row["user_id"]),
                "username": row["username"],
                "name": row["name"],
                "enabled": bool(row["enabled"]),
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    # ────────────────── 用户 / Agent 注册 ──────────────────

    def register_user(
        self,
        username: str,
        user_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        创建一个用户。

        参数：
          username  必填，唯一字符串
          user_id   可选。传入时会用指定的 id 创建用户：
                     - 这个 id 已被同一个 username 占用 → 幂等返回（视作已注册）
                     - 这个 id 已被另一个 username 占用 → 报 BusinessError（防误用）
                     - username 已存在但 id 不同 → 报 BusinessError
                     - 上面三种之外 → 新建
                    不传时走自增 id。

        返回：
          {"user_id": ..., "username": ..., "created": True/False, "created_at": ...}
        """
        if not username or not username.strip():
            raise BusinessError("username is required")
        username = username.strip()

        if user_id is not None:
            try:
                user_id = int(user_id)
            except (TypeError, ValueError):
                raise BusinessError("user_id must be an integer")
            if user_id <= 0:
                raise BusinessError("user_id must be a positive integer")

        with self.transaction() as conn:
            by_name = conn.execute(
                "SELECT id, username, created_at FROM users WHERE username = ?",
                (username,),
            ).fetchone()
            by_id = None
            if user_id is not None:
                by_id = conn.execute(
                    "SELECT id, username, created_at FROM users WHERE id = ?",
                    (user_id,),
                ).fetchone()

            # 1. username 与 id 都已存在
            if by_name is not None and by_id is not None:
                if int(by_name["id"]) != int(by_id["id"]):
                    raise BusinessError(
                        f"username '{username}' already mapped to user_id={by_name['id']}, "
                        f"but you passed user_id={user_id}"
                    )
                return {
                    "user_id": int(by_name["id"]),
                    "username": username,
                    "created": False,
                    "created_at": by_name["created_at"],
                }

            # 2. 只 username 存在
            if by_name is not None:
                if user_id is not None and int(by_name["id"]) != user_id:
                    raise BusinessError(
                        f"username '{username}' is already registered with "
                        f"user_id={by_name['id']}; cannot reassign to {user_id}"
                    )
                return {
                    "user_id": int(by_name["id"]),
                    "username": username,
                    "created": False,
                    "created_at": by_name["created_at"],
                }

            # 3. 只 id 存在(传了 user_id 但 username 不一样)
            if by_id is not None:
                raise BusinessError(
                    f"user_id={user_id} already taken by username='{by_id['username']}'"
                )

            # 4. 都不存在,新建
            if user_id is not None:
                cur = conn.execute(
                    "INSERT INTO users(id, username) VALUES (?, ?)",
                    (user_id, username),
                )
            else:
                cur = conn.execute(
                    "INSERT INTO users(username) VALUES (?)",
                    (username,),
                )
            return {
                "user_id": int(cur.lastrowid),
                "username": username,
                "created": True,
            }

    def register_agent(
        self,
        agent_id: str,
        user_id: int,
        name: Optional[str] = None,
        api_key: Optional[str] = None,
        enabled: bool = True,
    ) -> Dict[str, Any]:
        """
        为指定 user_id 注册一个 agent。agent_id 已存在则更新名字/api_key/启停。
        """
        if not agent_id or not agent_id.strip():
            raise BusinessError("agentId is required")
        agent_id = agent_id.strip()

        with self.transaction() as conn:
            user_row = conn.execute(
                "SELECT id FROM users WHERE id = ?", (user_id,)
            ).fetchone()
            if user_row is None:
                raise BusinessError(f"unknown user_id: {user_id}")

            existing = conn.execute(
                "SELECT id FROM agents WHERE id = ?", (agent_id,)
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO agents(id, user_id, name, api_key, enabled)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (agent_id, user_id, name, api_key, 1 if enabled else 0),
                )
                created = True
            else:
                conn.execute(
                    """
                    UPDATE agents
                    SET user_id = ?, name = ?, api_key = ?, enabled = ?
                    WHERE id = ?
                    """,
                    (user_id, name, api_key, 1 if enabled else 0, agent_id),
                )
                created = False

        return {
            "agent_id": agent_id,
            "user_id": int(user_id),
            "name": name,
            "enabled": enabled,
            "has_api_key": bool(api_key),
            "created": created,
        }

    def delete_agent(self, agent_id: str) -> bool:
        with self.transaction() as conn:
            cur = conn.execute("DELETE FROM agents WHERE id = ?", (agent_id,))
            return (cur.rowcount or 0) > 0

    # ────────────────── 漏问 / 查询日志 / 统计开关 ──────────────────

    def record_miss(
        self,
        user_id: int,
        agent_id: str,
        question: str,
        embedding: Iterable[float],
    ):
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO miss_questions(user_id, agent_id, question, embedding)
                VALUES (?, ?, ?, ?)
                """,
                (
                    user_id,
                    agent_id,
                    question,
                    json.dumps(list(embedding), ensure_ascii=False),
                ),
            )

    def log_query(
        self,
        user_id: int,
        agent_id: str,
        question: str,
        hit: bool,
        result_count: int,
        elapsed_ms: int,
    ):
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO query_logs(user_id, agent_id, question, hit, result_count, elapsed_ms)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    agent_id,
                    question,
                    1 if hit else 0,
                    int(result_count),
                    int(elapsed_ms),
                ),
            )

    def is_statistics_enabled(
        self,
        user_id: int,
        agent_id: str,
        global_default: bool,
    ) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT enabled FROM statistics_switch
                WHERE scope_type = 'AGENT' AND scope_id = ?
                """,
                (agent_id,),
            ).fetchone()
            if row is not None:
                return bool(row["enabled"])

            row = conn.execute(
                """
                SELECT enabled FROM statistics_switch
                WHERE scope_type = 'USER' AND scope_id = ?
                """,
                (str(user_id),),
            ).fetchone()
            if row is not None:
                return bool(row["enabled"])

        return bool(global_default)

    def toggle_statistics(self, scope_type: str, scope_id: str, enabled: bool):
        normalized = (scope_type or "").upper()
        if normalized not in {"USER", "AGENT"}:
            raise BusinessError("scopeType must be USER or AGENT")
        enabled_at = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S") if enabled else None
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO statistics_switch(scope_type, scope_id, enabled, enabled_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(scope_type, scope_id)
                DO UPDATE SET enabled = excluded.enabled, enabled_at = excluded.enabled_at
                """,
                (normalized, scope_id, 1 if enabled else 0, enabled_at),
            )

    def fetch_query_stats(self, scope_type: str, scope_id: str, days: int) -> Dict[str, int]:
        scope_type = (scope_type or "").upper()
        user_id = self.get_user_id_for_scope(scope_type, scope_id)
        since = (datetime.utcnow() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
        where = "user_id = ? AND created_at >= ?"
        params: List[Any] = [user_id, since]

        if scope_type == "AGENT":
            where += " AND agent_id = ?"
            params.append(scope_id)

        with self.connect() as conn:
            total = conn.execute(
                f"SELECT COUNT(*) AS c FROM query_logs WHERE {where}",
                params,
            ).fetchone()["c"]
            miss = conn.execute(
                f"SELECT COUNT(*) AS c FROM query_logs WHERE {where} AND hit = 0",
                params,
            ).fetchone()["c"]

        return {"user_id": user_id, "total": int(total), "miss": int(miss)}

    def fetch_miss_questions(
        self,
        scope_type: str,
        scope_id: str,
        days: int,
    ) -> List[Dict[str, Any]]:
        scope_type = (scope_type or "").upper()
        user_id = self.get_user_id_for_scope(scope_type, scope_id)
        since = (datetime.utcnow() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
        sql = """
            SELECT id, question, embedding
            FROM miss_questions
            WHERE user_id = ? AND created_at >= ?
        """
        params: List[Any] = [user_id, since]

        if scope_type == "AGENT":
            sql += " AND agent_id = ?"
            params.append(scope_id)

        sql += " ORDER BY created_at DESC"
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()

        return [
            {
                "id": int(row["id"]),
                "question": row["question"],
                "embedding": json.loads(row["embedding"]),
            }
            for row in rows
        ]

    def cleanup_expired_miss_questions(self, retain_days: int) -> int:
        deadline = (datetime.utcnow() - timedelta(days=retain_days)).strftime("%Y-%m-%d %H:%M:%S")
        with self.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM miss_questions WHERE created_at < ?",
                (deadline,),
            )
            deleted = cur.rowcount or 0
        return int(deleted)

    # ────────────────── 请求级日志（Dashboard 用） ──────────────────

    def insert_request_log(self, payload: Dict[str, Any]) -> int:
        with self.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO request_logs(
                    request_id, server_port, method, path,
                    agent_id, user_id, status_code, elapsed_ms,
                    request_body, response_body, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    payload.get("request_id"),
                    payload.get("server_port"),
                    payload.get("method"),
                    payload.get("path"),
                    payload.get("agent_id"),
                    payload.get("user_id"),
                    int(payload.get("status_code") or 0),
                    int(payload.get("elapsed_ms") or 0),
                    payload.get("request_body"),
                    payload.get("response_body"),
                    payload.get("error"),
                ),
            )
            return int(cur.lastrowid)

    def fetch_request_logs(
        self,
        limit: int = 100,
        path_prefix: Optional[str] = None,
        agent_id: Optional[str] = None,
        before_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM request_logs WHERE 1=1"
        params: List[Any] = []
        if path_prefix:
            sql += " AND path LIKE ?"
            params.append(path_prefix.rstrip("%") + "%")
        if agent_id:
            sql += " AND agent_id = ?"
            params.append(agent_id)
        if before_id is not None:
            sql += " AND id < ?"
            params.append(int(before_id))
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(int(max(1, min(limit, 500))))

        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()

        return [
            {
                "id": int(row["id"]),
                "request_id": row["request_id"],
                "server_port": row["server_port"],
                "method": row["method"],
                "path": row["path"],
                "agent_id": row["agent_id"],
                "user_id": row["user_id"],
                "status_code": int(row["status_code"]),
                "elapsed_ms": int(row["elapsed_ms"]),
                "request_body": row["request_body"],
                "response_body": row["response_body"],
                "error": row["error"],
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def clear_request_logs(self, before_days: Optional[int] = None) -> int:
        with self.transaction() as conn:
            if before_days is None:
                cur = conn.execute("DELETE FROM request_logs")
            else:
                deadline = (datetime.utcnow() - timedelta(days=before_days)).strftime(
                    "%Y-%m-%d %H:%M:%S"
                )
                cur = conn.execute(
                    "DELETE FROM request_logs WHERE created_at < ?",
                    (deadline,),
                )
            return int(cur.rowcount or 0)