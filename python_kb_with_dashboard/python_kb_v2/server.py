"""
RAG Knowledge Base · Python 主服务

启动后会同时拉起两个 HTTP 服务（如启用）：
  - 主端口 (HOST:PORT)         —— /internal/**、/__dashboard、原 Python 旧接口
  - 测试端口 (TEST_HOST:TEST_PORT) —— 仅 /test/**、/health（屏蔽 /internal、/__dashboard）

Dashboard 永远只在主端口暴露，避免对外端口被扫到。
"""

import json
import logging
import os
import tempfile
import traceback
from logging.handlers import TimedRotatingFileHandler
from threading import Thread
from typing import Any, Dict, Optional

from dotenv import load_dotenv
from flask import Flask, jsonify, request
from werkzeug.serving import make_server

from dashboard import RequestBus, install_request_logger, register_dashboard
from kb_manager import KnowledgeBaseManager
from retriever import HybridRetriever
from stats_service import CleanupScheduler, StatisticsService
from storage import AuthError, BusinessError, Database
from vector_store import VectorStore


# ─────────────────────────── 配置 ───────────────────────────

load_dotenv()

MAIN_HOST = os.getenv("HOST", "127.0.0.1")
MAIN_PORT = int(os.getenv("PORT", "8080"))
TEST_SERVER_ENABLED = os.getenv("TEST_SERVER_ENABLED", "true").lower() == "true"
TEST_HOST = os.getenv("TEST_HOST", "0.0.0.0")
TEST_PORT = int(os.getenv("TEST_PORT", "18080"))
RETURN_TOP_N = int(os.getenv("RETURN_TOP_N", "5"))
TIMEOUT_S = float(os.getenv("TIMEOUT_S", "15"))
SIMILARITY_THRESHOLD = float(os.getenv("SIMILARITY_THRESHOLD", "0.70"))
MISS_MIN_HIT_COUNT = int(os.getenv("MISS_MIN_HIT_COUNT", "1"))
STATS_ENABLED = os.getenv("STATS_ENABLED", "false").lower() == "true"
CLUSTER_COUNT = int(os.getenv("CLUSTER_COUNT", "10"))
SAMPLES_PER_CLUSTER = int(os.getenv("SAMPLES_PER_CLUSTER", "5"))
MIN_CLUSTER_SAMPLES = int(os.getenv("MIN_CLUSTER_SAMPLES", "20"))
MISS_RETAIN_DAYS = int(os.getenv("MISS_RETAIN_DAYS", "90"))
DEFAULT_AGENT_ID = os.getenv("DEFAULT_AGENT_ID", "agent-demo-001")
DEFAULT_API_KEY = os.getenv("DEFAULT_API_KEY", "test-api-key-001")


# ─────────────────────────── 日志 ───────────────────────────

LOG_DIR = "logs"
os.makedirs(LOG_DIR, exist_ok=True)

formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s - %(message)s")

file_handler = TimedRotatingFileHandler(
    filename=os.path.join(LOG_DIR, "rag_server.log"),
    when="midnight",
    interval=1,
    backupCount=90,
    encoding="utf-8",
)
file_handler.suffix = "%Y-%m-%d"
file_handler.setFormatter(formatter)

console_handler = logging.StreamHandler()
console_handler.setFormatter(formatter)

logging.root.setLevel(logging.INFO)
logging.root.handlers.clear()
logging.root.addHandler(file_handler)
logging.root.addHandler(console_handler)

# Werkzeug 默认会在 console 打印每条访问日志，会和 Dashboard 重复。
# 把它降为 WARNING，仅保留报错；如需排查可临时改回 INFO。
logging.getLogger("werkzeug").setLevel(logging.WARNING)

logger = logging.getLogger("rag_server")


# ─────────────────────────── Flask ───────────────────────────

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 50 * 1024 * 1024

db = Database()
store = VectorStore()
kb_mgr = KnowledgeBaseManager(store=store, db=db)
retriever = HybridRetriever(store)
stats_service = StatisticsService(
    db=db,
    cluster_count=CLUSTER_COUNT,
    samples_per_cluster=SAMPLES_PER_CLUSTER,
    min_samples=MIN_CLUSTER_SAMPLES,
)


# ─────────────────────────── 启动期：迁移旧数据 ───────────────────────────

def _migrate_legacy_state():
    loaded = store.load()
    db_chunks = db.count_chunks()
    default_user_id = db.resolve_user_id(DEFAULT_AGENT_ID, DEFAULT_API_KEY)

    if (
        db_chunks == 0
        and loaded
        and store.metadata
        and "chunk_id" not in store.metadata[0]
    ):
        legacy_vectors = store._matrix().copy()
        legacy_records = []
        for idx, item in enumerate(store.metadata):
            legacy_records.append(
                {
                    "source": item.get("source", "legacy.md"),
                    "content": item["content"],
                    "has_table": bool(item.get("has_table")),
                    "embedding": legacy_vectors[idx].tolist(),
                }
            )
        imported = db.import_legacy_chunks(default_user_id, legacy_records)
        logger.info("[Migration] imported %s legacy chunks from old FAISS metadata", imported)
        kb_mgr.refresh_store()
        return

    if db_chunks == 0:
        legacy_files = kb_mgr.legacy_flat_markdown_files()
        if legacy_files and os.getenv("OPENAI_API_KEY"):
            try:
                migrated = kb_mgr.migrate_legacy_flat_files(default_user_id)
                logger.info("[Migration] migrated %s legacy markdown files into sqlite", migrated)
            except Exception as exc:
                logger.warning("[Migration] legacy markdown auto-ingest failed: %s", exc)
            return
        if legacy_files:
            logger.warning(
                "[Migration] found legacy markdown files but skipped auto-ingest "
                "because OPENAI_API_KEY is missing"
            )

    if (
        not loaded
        or store.total != db.count_chunks()
        or (store.metadata and "chunk_id" not in store.metadata[0])
    ):
        kb_mgr.refresh_store()


_migrate_legacy_state()
retriever.rebuild_bm25()

cleanup_scheduler = CleanupScheduler(db=db, retain_days=MISS_RETAIN_DAYS)
cleanup_scheduler.start()


# ─────────────────────────── Dashboard 安装 ───────────────────────────

bus = RequestBus(db=db)
install_request_logger(app, bus, ignore_prefixes=("/static/", "/favicon.ico"))
register_dashboard(app, bus, db, internal_port=MAIN_PORT)


# ─────────────────────────── 多线程 server ───────────────────────────

class ServerThread(Thread):
    def __init__(self, flask_app: Flask, host: str, port: int):
        super().__init__(daemon=True)
        self.server = make_server(host, port, flask_app, threaded=True)
        self._host = host
        self._port = port

    def run(self):
        logger.info("server thread serving on http://%s:%s", self._host, self._port)
        self.server.serve_forever()


def _request_port() -> Optional[int]:
    raw = request.environ.get("SERVER_PORT")
    if raw:
        try:
            return int(raw)
        except ValueError:
            return None
    host = request.host.split(":")[-1]
    try:
        return int(host)
    except ValueError:
        return None


# ─────────────────────────── 工具函数 ───────────────────────────

def _extract_query_from_vapi(body: Dict[str, Any]) -> Optional[str]:
    try:
        tool_calls = body.get("message", {}).get("toolCalls", [])
        if tool_calls:
            args = tool_calls[0].get("function", {}).get("arguments", {})
            if isinstance(args, str):
                args = json.loads(args)
            query = args.get("query", "").strip()
            return query or None
    except Exception:
        logger.warning("[parse] failed to extract VAPI query")
    return None


def _extract_tool_call_id(body: Dict[str, Any]) -> Optional[str]:
    try:
        tool_calls = body.get("message", {}).get("toolCalls", [])
        if tool_calls:
            return tool_calls[0].get("id")
    except Exception:
        return None
    return None


def _pick_str(body: Dict[str, Any], field: str, fallback: Optional[str] = None) -> Optional[str]:
    value = body.get(field)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return fallback


def _to_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def _extract_agent_id_from_vapi(body: Dict[str, Any]) -> Optional[str]:
    """
    VAPI tool-call 请求的 body 里没有 agentId 字段。
    优先尝试从以下位置识别 agent 标识：
      1. message.assistant.id        ← VAPI 的 assistant 唯一标识（首选）
      2. message.toolWithToolCallList[0].function.name  ← 备用：工具名兜底
    """
    msg = body.get("message")
    if not isinstance(msg, dict):
        return None
    assistant = msg.get("assistant")
    if isinstance(assistant, dict):
        aid = assistant.get("id")
        if isinstance(aid, str) and aid.strip():
            return aid.strip()
    return None


def _parse_search_request(
    body: Dict[str, Any],
    header_agent_id: Optional[str] = None,
    header_api_key: Optional[str] = None,
):
    agent_id = _pick_str(body, "agentId", header_agent_id)
    if not agent_id:
        # 兜底：VAPI 风格的请求里 agentId 藏在 message.assistant.id
        agent_id = _extract_agent_id_from_vapi(body)
    api_key = _pick_str(body, "apiKey", header_api_key)
    query = _pick_str(body, "query", _extract_query_from_vapi(body))
    top_n = body.get("topN", body.get("top_k"))
    threshold = body.get("threshold")
    return agent_id, api_key, query, top_n, threshold


def _build_vapi_response(tool_call_id: Optional[str], results: list) -> Dict[str, Any]:
    if not results:
        result_text = "Knowledge base returned no relevant results."
    else:
        parts = []
        for item in results:
            similarity = item.get("similarity", 0.0)
            parts.append(
                f"[Source: {item.get('source', 'unknown')} | "
                f"Similarity: {similarity:.3f}]\n{item['content']}"
            )
        result_text = "\n\n---\n\n".join(parts)

    return {
        "results": [
            {
                "toolCallId": tool_call_id or "unknown",
                "result": result_text,
            }
        ]
    }


# ─────────────────────────── 检索核心 ───────────────────────────

def _search(
    agent_id: str,
    api_key: Optional[str],
    query: str,
    top_n: Optional[Any],
    threshold: Optional[Any],
) -> Dict[str, Any]:
    user_id = db.resolve_user_id(agent_id, api_key)
    top_n_value = int(top_n) if top_n not in (None, "") else RETURN_TOP_N
    threshold_value = float(threshold) if threshold not in (None, "") else SIMILARITY_THRESHOLD

    pipeline = retriever.search(
        query=query,
        user_id=user_id,
        threshold=threshold_value,
        timeout_s=TIMEOUT_S,
        return_n=top_n_value,
        final_top_k=max(top_n_value, RETURN_TOP_N),
    )

    results = []
    for item in pipeline["results"]:
        results.append(
            {
                "chunkId": item["chunk_id"],
                "fileId": item["file_id"],
                "source": item["source"],
                "content": item["content"],
                "similarity": round(float(item.get("similarity", 0.0)), 6),
            }
        )

    elapsed_ms = round(pipeline["elapsed"] * 1000)
    hit = len(results) >= MISS_MIN_HIT_COUNT

    if not hit:
        db.record_miss(user_id, agent_id, query, pipeline["query_vector"].tolist())
    if db.is_statistics_enabled(user_id=user_id, agent_id=agent_id, global_default=STATS_ENABLED):
        db.log_query(
            user_id=user_id,
            agent_id=agent_id,
            question=query,
            hit=hit,
            result_count=len(results),
            elapsed_ms=elapsed_ms,
        )

    response = {
        "query": query,
        "totalResults": len(results),
        "elapsedMs": elapsed_ms,
        "hit": hit,
        "stage": pipeline["stage"],
        "results": results,
    }
    logger.info(
        "[search] agent=%s hit=%s n=%s elapsed=%sms q=%s",
        agent_id, hit, len(results), elapsed_ms, query[:80],
    )
    return response


# ─────────────────────────── 端口路由限制 ───────────────────────────

@app.before_request
def restrict_routes_by_port():
    """
    端口隔离规则：
      - 测试端口（TEST_PORT）：禁止 /internal/** 和 /__dashboard
      - 主端口（MAIN_PORT）：放开所有
    在 dashboard 模块自身的 before_request 中已经跳过 /__dashboard 路径，
    本钩子专门负责端口级访问控制，先于业务执行。
    """
    current_port = _request_port()
    if current_port == TEST_PORT and TEST_PORT != MAIN_PORT:
        if request.path.startswith("/internal/") or request.path.startswith("/__dashboard"):
            return jsonify({"error": "forbidden on test port"}), 403
    return None


# ─────────────────────────── 错误处理 ───────────────────────────

@app.errorhandler(AuthError)
def handle_auth_error(exc):
    return jsonify({"error": str(exc)}), 401


@app.errorhandler(BusinessError)
def handle_business_error(exc):
    return jsonify({"error": str(exc)}), 400


@app.errorhandler(Exception)
def handle_unexpected_error(exc):
    """
    通用兜底：
      - HTTPException（404/405/...）属于"路由没找到"或"方法不允许"，
        是正常 4xx 响应，不应被当成内部错误打 traceback。
        直接交回 Flask 原生处理即可。
      - 其余才是真的内部错误，记录 traceback 并返回 500。
    """
    from werkzeug.exceptions import HTTPException
    if isinstance(exc, HTTPException):
        return jsonify({"error": exc.description}), exc.code
    logger.error("[server] unexpected error: %s\n%s", exc, traceback.format_exc())
    return jsonify({"error": "internal server error"}), 500


# ─────────────────────────── 路由 ───────────────────────────

@app.route("/favicon.ico")
def favicon():
    """避免浏览器自动请求 /favicon.ico 触发 404 噪音。"""
    return ("", 204)


@app.route("/", methods=["GET", "POST"])
def root():
    if request.method == "GET":
        return health()

    body = request.get_json(silent=True) or {}
    agent_id, api_key, query, top_n, threshold = _parse_search_request(
        body,
        request.headers.get("X-Agent-Id"),
        request.headers.get("X-Api-Key"),
    )
    if not query:
        raise BusinessError("query is required")
    response = _search(agent_id=agent_id, api_key=api_key, query=query, top_n=top_n, threshold=threshold)
    return jsonify(_build_vapi_response(_extract_tool_call_id(body), response["results"]))


@app.route("/retrieve", methods=["POST"])
def retrieve():
    body = request.get_json(silent=True) or {}
    agent_id, api_key, query, top_n, threshold = _parse_search_request(body)
    if not query:
        raise BusinessError("query is required")
    return jsonify(_search(agent_id=agent_id, api_key=api_key, query=query, top_n=top_n, threshold=threshold))


# ── 内部 API ──

@app.route("/internal/kb/add", methods=["POST"])
def internal_add():
    body = request.get_json(silent=True) or {}
    user_id = db.resolve_user_id(_pick_str(body, "agentId"), _pick_str(body, "apiKey"))
    result = kb_mgr.add_content(
        user_id=user_id,
        filename=_pick_str(body, "filename") or "",
        content=_pick_str(body, "content") or "",
    )
    retriever.rebuild_bm25()
    return jsonify(result)


@app.route("/internal/kb/delete", methods=["POST"])
def internal_delete():
    body = request.get_json(silent=True) or {}
    user_id = db.resolve_user_id(_pick_str(body, "agentId"), _pick_str(body, "apiKey"))
    result = kb_mgr.delete_file(user_id=user_id, filename=_pick_str(body, "filename") or "")
    retriever.rebuild_bm25()
    return jsonify(result)


@app.route("/internal/kb/search", methods=["POST"])
def internal_search():
    body = request.get_json(silent=True) or {}
    agent_id, api_key, query, top_n, threshold = _parse_search_request(body)
    if not query:
        raise BusinessError("query is required")
    return jsonify(_search(agent_id=agent_id, api_key=api_key, query=query, top_n=top_n, threshold=threshold))


@app.route("/internal/kb/files", methods=["GET"])
def internal_files():
    agent_id = request.args.get("agentId")
    api_key = request.args.get("apiKey")
    user_id = db.resolve_user_id(agent_id, api_key)
    files = kb_mgr.list_files(user_id)
    return jsonify({"total": len(files), "files": files})


# ────────────── 用户 / Agent 注册（Onboarding API）──────────────
#
#  典型流程：
#     1) POST /internal/users         body: {"username":"company_a"}        → user_id
#     2) POST /internal/agents        body: {"agentId":"<vapi_assistant_id>", "userId":..., "name":"..."}
#     3) POST /internal/kb/add        body: {"agentId":"<vapi_assistant_id>", "filename":"...", "content":"..."}
#
#  之后 VAPI 把请求打过来，message.assistant.id 与第 2 步的 agentId 相等，
#  服务自动识别并路由到该用户的知识库。

@app.route("/internal/users", methods=["POST"])
def register_user():
    """
    注册一个用户。
    body:
      {
        "username": "company_a",   # 必填，唯一字符串
        "userId":   42             # 选填。传则用此 id 创建（适合外部已有用户体系）
                                   #        不传则使用自增 id
      }
    幂等：同 username + 同 userId 重复调用，返回 created=false。
    冲突：username 与 userId 任一已存在但与对方不匹配 → 400。
    """
    body = request.get_json(silent=True) or {}
    username = _pick_str(body, "username")
    if not username:
        raise BusinessError("username is required")
    user_id = body.get("userId")
    return jsonify(db.register_user(username=username, user_id=user_id))


@app.route("/internal/users", methods=["GET"])
def list_users():
    """列出所有用户（含 agent 数）。"""
    with db.connect() as conn:
        rows = conn.execute(
            """
            SELECT u.id, u.username, u.created_at,
                   (SELECT COUNT(*) FROM agents a WHERE a.user_id = u.id) AS agent_count,
                   (SELECT COUNT(*) FROM knowledge_files f WHERE f.user_id = u.id) AS file_count
            FROM users u ORDER BY u.id
            """
        ).fetchall()
    users = [
        {
            "user_id": int(r["id"]),
            "username": r["username"],
            "created_at": r["created_at"],
            "agentCount": int(r["agent_count"]),
            "fileCount": int(r["file_count"]),
        }
        for r in rows
    ]
    return jsonify({"total": len(users), "users": users})


@app.route("/internal/agents", methods=["POST"])
def register_agent():
    """
    为某用户注册一个 agent。

    body 至少要能确定一个 user：
      - 传 userId      → 直接使用（要求该 user 已存在）
      - 或同时传 userId + username → 自动 register_user（可指定自定义 id）
      - 或仅传 username → 自动 register_user（自增 id）

    其余字段：
      "agentId":  "..."                必填，建议用 VAPI assistant.id
      "name":     "..."                选填
      "apiKey":   "..."                选填，非空则后续请求需匹配
      "enabled":  true                 选填，默认 true
    """
    body = request.get_json(silent=True) or {}
    agent_id = _pick_str(body, "agentId")
    if not agent_id:
        raise BusinessError("agentId is required")

    user_id = body.get("userId")
    username = _pick_str(body, "username")

    if username:
        # 走 register_user：同时传了 userId 也支持，会做一致性校验
        user_id = db.register_user(username=username, user_id=user_id)["user_id"]
    elif user_id is None:
        raise BusinessError("either userId or username is required")
    try:
        user_id = int(user_id)
    except (TypeError, ValueError):
        raise BusinessError("userId must be an integer")

    return jsonify(
        db.register_agent(
            agent_id=agent_id,
            user_id=user_id,
            name=_pick_str(body, "name"),
            api_key=_pick_str(body, "apiKey"),
            enabled=_to_bool(body.get("enabled", True), default=True),
        )
    )


@app.route("/internal/agents", methods=["GET"])
def list_agents_route():
    return jsonify({"total": db.count_agents(), "agents": db.list_agents()})


@app.route("/internal/agents/<agent_id>", methods=["DELETE"])
def delete_agent_route(agent_id: str):
    deleted = db.delete_agent(agent_id)
    if not deleted:
        raise BusinessError(f"agent not found: {agent_id}")
    return jsonify({"success": True, "agentId": agent_id})


# ────────────── 直接按 userId 操作知识库（不需要 agent）──────────────
#
# 知识库本来就挂在 user 上，agent 仅是"鉴权 + 路由"用的标识。
# 下面这组接口完全绕开 agent，方便你在管理后台 / 入库脚本里
# 用 user_id 直接写入——典型场景：用户已经在你自己的系统里有 user_id，
# 但不一定有 agent；或者你用一个文件批量入库脚本，无需关心 agent。
#
# 这些接口仅在主端口（127.0.0.1）暴露，不会被外部端口访问到。

def _ensure_user_exists(user_id: int) -> int:
    """校验 user_id 必须真实存在；返回规范化后的 int。"""
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        raise BusinessError("userId must be an integer")
    with db.connect() as conn:
        row = conn.execute("SELECT id FROM users WHERE id = ?", (uid,)).fetchone()
    if row is None:
        raise BusinessError(f"unknown user_id: {uid}")
    return uid


@app.route("/internal/users/<int:user_id>/files", methods=["POST"])
def user_kb_add(user_id: int):
    """
    用 userId 直接给某用户的知识库写入（JSON 体）。
    body:
      {
        "filename": "manual.md",
        "content":  "..."             # 任选其一：文件内容
      }
    或：
      {
        "filename": "manual.md",
        "filepath": "C:\\\\path\\\\to\\\\file.md"   # 由服务自己读盘（要求服务能访问该路径）
      }
    若 filename 省略，filepath 模式会自动取 basename。
    """
    user_id = _ensure_user_exists(user_id)
    body = request.get_json(silent=True) or {}

    filename = _pick_str(body, "filename")
    content = _pick_str(body, "content")
    filepath = _pick_str(body, "filepath")

    if filepath and not content:
        if not os.path.isfile(filepath):
            raise BusinessError(f"filepath not found on server: {filepath}")
        with open(filepath, "r", encoding="utf-8") as f:
            content = f.read()
        if not filename:
            filename = os.path.basename(filepath)
            if not filename.endswith(".md"):
                filename = os.path.splitext(filename)[0] + ".md"

    if not filename:
        raise BusinessError("filename is required (or pass filepath)")
    if not content:
        raise BusinessError("either content or filepath is required")

    result = kb_mgr.add_content(user_id=user_id, filename=filename, content=content)
    retriever.rebuild_bm25()
    return jsonify(result)


@app.route("/internal/users/<int:user_id>/files/upload", methods=["POST"])
def user_kb_upload(user_id: int):
    """
    用 userId 直接给某用户的知识库写入（multipart/form-data）。
    form fields:
      file       —— 文件本体（必填）
      filename   —— 选填，覆盖默认文件名
    """
    user_id = _ensure_user_exists(user_id)
    if "file" not in request.files:
        raise BusinessError("file is required")
    uploaded = request.files["file"]
    if not uploaded.filename:
        raise BusinessError("filename is required")
    filename = request.form.get("filename") or os.path.basename(uploaded.filename)

    # Windows 上 NamedTemporaryFile 持有的句柄会让 os.unlink 失败，
    # 所以先拿到路径就立刻关闭句柄，再用 try/finally 安全删除。
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".md")
    tmp_path = tmp.name
    tmp.close()  # 关键：先关掉 NamedTemporaryFile 自己持有的句柄
    try:
        uploaded.save(tmp_path)
        result = kb_mgr.ingest_file(user_id=user_id, filepath=tmp_path, filename=filename)
    finally:
        try:
            os.unlink(tmp_path)
        except OSError as e:
            logger.warning("[upload] failed to remove temp file %s: %s", tmp_path, e)
    retriever.rebuild_bm25()
    return jsonify(result)


@app.route("/internal/users/<int:user_id>/files", methods=["GET"])
def user_kb_list(user_id: int):
    user_id = _ensure_user_exists(user_id)
    files = kb_mgr.list_files(user_id)
    return jsonify({"userId": user_id, "total": len(files), "files": files})


@app.route("/internal/users/<int:user_id>/files/<path:filename>", methods=["DELETE"])
def user_kb_delete(user_id: int, filename: str):
    user_id = _ensure_user_exists(user_id)
    result = kb_mgr.delete_file(user_id=user_id, filename=filename)
    retriever.rebuild_bm25()
    return jsonify(result)


@app.route("/internal/stats/toggle", methods=["POST"])
def stats_toggle():
    body = request.get_json(silent=True) or {}
    scope_type = _pick_str(body, "scopeType", "AGENT") or "AGENT"
    scope_id = _pick_str(body, "scopeId")
    enabled = _to_bool(body.get("enabled", True), default=True)
    if not scope_id:
        raise BusinessError("scopeId is required")
    db.toggle_statistics(scope_type=scope_type, scope_id=scope_id, enabled=enabled)
    return jsonify(
        {
            "success": True,
            "scopeType": scope_type.upper(),
            "scopeId": scope_id,
            "enabled": enabled,
        }
    )


@app.route("/internal/stats/report", methods=["GET"])
def stats_report():
    scope_type = request.args.get("scopeType", "AGENT")
    scope_id = request.args.get("scopeId")
    days = int(request.args.get("days", "30"))
    if not scope_id:
        raise BusinessError("scopeId is required")
    return jsonify(
        stats_service.generate_report(scope_type=scope_type, scope_id=scope_id, days=days)
    )


# ── 测试 API ──

@app.route("/test/search", methods=["POST"])
def test_search():
    body = request.get_json(silent=True) or {}
    agent_id, api_key, query, top_n, threshold = _parse_search_request(body)
    if not query:
        raise BusinessError("query is required")
    return jsonify(_search(agent_id=agent_id, api_key=api_key, query=query, top_n=top_n, threshold=threshold))


@app.route("/test/vapi", methods=["POST"])
def test_vapi():
    body = request.get_json(silent=True) or {}
    agent_id, api_key, query, top_n, threshold = _parse_search_request(
        body,
        request.headers.get("X-Agent-Id"),
        request.headers.get("X-Api-Key"),
    )
    if not query:
        raise BusinessError("query is required")
    response = _search(agent_id=agent_id, api_key=api_key, query=query, top_n=top_n, threshold=threshold)
    return jsonify(_build_vapi_response(_extract_tool_call_id(body), response["results"]))


# ── 兼容旧 Python 版接口 ──

@app.route("/files", methods=["GET"])
def legacy_list_files():
    agent_id = request.args.get("agentId")
    api_key = request.args.get("apiKey")
    user_id = db.resolve_user_id(agent_id, api_key)
    files = kb_mgr.list_files(user_id)
    return jsonify({"files": files, "totalFiles": len(files), "totalVectors": store.total})


@app.route("/files/upload", methods=["POST"])
def legacy_upload():
    if "file" not in request.files:
        raise BusinessError("file is required")
    uploaded = request.files["file"]
    agent_id = request.form.get("agentId")
    api_key = request.form.get("apiKey")
    user_id = db.resolve_user_id(agent_id, api_key)
    if not uploaded.filename:
        raise BusinessError("filename is required")
    filename = os.path.basename(uploaded.filename)

    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".md")
    tmp_path = tmp.name
    tmp.close()
    try:
        uploaded.save(tmp_path)
        result = kb_mgr.ingest_file(user_id=user_id, filepath=tmp_path, filename=filename)
    finally:
        try:
            os.unlink(tmp_path)
        except OSError as e:
            logger.warning("[upload] failed to remove temp file %s: %s", tmp_path, e)
    retriever.rebuild_bm25()
    return jsonify(result)


@app.route("/files/<filename>", methods=["DELETE"])
def legacy_delete(filename: str):
    body = request.get_json(silent=True) or {}
    agent_id = request.args.get("agentId") or body.get("agentId")
    api_key = request.args.get("apiKey") or body.get("apiKey")
    user_id = db.resolve_user_id(agent_id, api_key)
    result = kb_mgr.delete_file(user_id=user_id, filename=filename)
    retriever.rebuild_bm25()
    return jsonify(result)


@app.route("/health", methods=["GET"])
def health():
    return jsonify(
        {
            "status": "ok",
            "mainHost": MAIN_HOST,
            "mainPort": MAIN_PORT,
            "testServerEnabled": TEST_SERVER_ENABLED,
            "testPort": TEST_PORT if TEST_SERVER_ENABLED else None,
            "totalVectors": store.total,
            "totalFiles": db.count_files(),
            "totalAgents": db.count_agents(),
            "dashboard": f"http://{MAIN_HOST}:{MAIN_PORT}/__dashboard",
        }
    )


# ─────────────────────────── 启动 ───────────────────────────

if __name__ == "__main__":
    if TEST_SERVER_ENABLED and TEST_PORT != MAIN_PORT:
        logger.info("starting test server on http://%s:%s", TEST_HOST, TEST_PORT)
        ServerThread(app, TEST_HOST, TEST_PORT).start()

    logger.info("starting main server on http://%s:%s", MAIN_HOST, MAIN_PORT)
    logger.info("dashboard available at http://%s:%s/__dashboard", MAIN_HOST, MAIN_PORT)
    app.run(host=MAIN_HOST, port=MAIN_PORT, debug=False, use_reloader=False, threaded=True)