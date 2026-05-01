"""
Dashboard 模块。

提供两件事：
  1. RequestBus —— 进程内事件总线，将每次 HTTP 请求生成一个事件，
     广播给所有订阅者（SSE 连接）。同时把事件持久化到 SQLite (request_logs)。
  2. register_dashboard(app, bus, db) —— 把 Dashboard 路由注册进 Flask：
     - GET  /__dashboard            可视化页面
     - GET  /__dashboard/stream     Server-Sent Events 实时推送
     - GET  /__dashboard/logs       分页查询历史日志（SQLite）
     - POST /__dashboard/clear      清空历史日志
     - GET  /__dashboard/summary    汇总指标（请求总数、QPS、命中率等）
     - GET  /__dashboard/agents     agent 列表（方便页面下拉过滤）

设计要点：
  - SSE 连接中断不会阻塞主流程：每个订阅者用独立 Queue，主线程 publish 时只 put_nowait。
  - 队列满（订阅者卡住）时丢弃最早消息，保证发布端永不被阻塞。
  - Dashboard 路径全部以 `/__dashboard` 前缀，便于在 PortAccessFilter 中识别。
"""

from __future__ import annotations

import json
import logging
import queue
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from flask import Flask, Response, jsonify, render_template, request

logger = logging.getLogger(__name__)


# ────────────────── 事件总线 ──────────────────

class RequestBus:
    """进程内的发布-订阅总线。"""

    def __init__(self, db, max_history: int = 200, queue_capacity: int = 1024):
        self._db = db
        self._lock = threading.Lock()
        self._subscribers: List[queue.Queue] = []
        self._history: List[Dict[str, Any]] = []   # 内存中保留最近 N 条，新连接进入立刻看到
        self._max_history = max_history
        self._queue_capacity = queue_capacity

    # ── 发布端 ──

    def publish(self, event: Dict[str, Any]):
        """广播一个事件给所有订阅者，并持久化到 SQLite。"""
        # 1. 持久化（失败不影响推送）
        try:
            inserted_id = self._db.insert_request_log(event)
            event = dict(event)
            event["id"] = inserted_id
        except Exception as exc:
            logger.warning("[Dashboard] persist log failed: %s", exc)

        # 2. 内存历史
        with self._lock:
            self._history.append(event)
            if len(self._history) > self._max_history:
                self._history = self._history[-self._max_history:]
            subs = list(self._subscribers)

        # 3. 广播
        for q in subs:
            try:
                q.put_nowait(event)
            except queue.Full:
                # 订阅者太慢，丢一个最早的腾出空间
                try:
                    q.get_nowait()
                    q.put_nowait(event)
                except Exception:
                    pass

    # ── 订阅端 ──

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=self._queue_capacity)
        with self._lock:
            self._subscribers.append(q)
            # 把内存历史先一次性发给新订阅者
            for event in self._history:
                try:
                    q.put_nowait(event)
                except queue.Full:
                    break
        return q

    def unsubscribe(self, q: queue.Queue):
        with self._lock:
            try:
                self._subscribers.remove(q)
            except ValueError:
                pass


# ────────────────── Flask 集成 ──────────────────

DASHBOARD_PREFIX = "/__dashboard"


def install_request_logger(app: Flask, bus: RequestBus, ignore_prefixes=()):
    """
    安装 before_request / after_request 钩子，自动把所有请求记录到 bus。
    Dashboard 自身的请求会被跳过，避免无限刷新。
    """

    ignore_prefixes = tuple(ignore_prefixes) + (DASHBOARD_PREFIX,)

    @app.before_request
    def _start_timer():
        if any(request.path.startswith(p) for p in ignore_prefixes):
            return None
        request.environ["__rl_start"] = time.perf_counter()
        request.environ["__rl_id"] = uuid.uuid4().hex[:12]
        # 抓取请求体（JSON / form），最大 16KB
        try:
            if request.is_json:
                body = request.get_json(silent=True) or {}
                request.environ["__rl_body"] = _truncate_text(
                    json.dumps(body, ensure_ascii=False), 16_000
                )
                request.environ["__rl_agent_id"] = body.get("agentId") if isinstance(body, dict) else None
            elif request.form:
                request.environ["__rl_body"] = _truncate_text(
                    json.dumps(dict(request.form), ensure_ascii=False), 16_000
                )
                request.environ["__rl_agent_id"] = request.form.get("agentId")
            elif request.args:
                request.environ["__rl_body"] = _truncate_text(
                    json.dumps(dict(request.args), ensure_ascii=False), 16_000
                )
                request.environ["__rl_agent_id"] = request.args.get("agentId")
            else:
                request.environ["__rl_body"] = ""
                request.environ["__rl_agent_id"] = None
        except Exception:
            request.environ["__rl_body"] = ""
            request.environ["__rl_agent_id"] = None
        return None

    @app.after_request
    def _publish(response):
        if any(request.path.startswith(p) for p in ignore_prefixes):
            return response
        start = request.environ.get("__rl_start")
        if start is None:
            return response

        elapsed_ms = int((time.perf_counter() - start) * 1000)
        try:
            text = response.get_data(as_text=True)
        except Exception:
            text = ""

        event = {
            "request_id": request.environ.get("__rl_id"),
            "server_port": _request_port(),
            "method": request.method,
            "path": request.path,
            "agent_id": request.environ.get("__rl_agent_id"),
            "user_id": None,  # service 层填进来太麻烦，前端不强需要
            "status_code": response.status_code,
            "elapsed_ms": elapsed_ms,
            "request_body": request.environ.get("__rl_body") or "",
            "response_body": _truncate_text(text, 16_000),
            "error": None if response.status_code < 400 else _extract_error_msg(text),
            "created_at": _now_str(),
        }
        try:
            bus.publish(event)
        except Exception as exc:
            logger.warning("[Dashboard] publish failed: %s", exc)
        return response


def register_dashboard(app: Flask, bus: RequestBus, db, internal_port: Optional[int] = None):
    """挂载 Dashboard 路由。建议只在内部端口暴露（PortAccessFilter 中处理）。"""

    @app.route(DASHBOARD_PREFIX, methods=["GET"])
    def dashboard_home():
        return render_template("dashboard.html")

    @app.route(f"{DASHBOARD_PREFIX}/stream", methods=["GET"])
    def dashboard_stream():
        q = bus.subscribe()

        def gen():
            try:
                # 立刻发一个心跳，让浏览器尽快确认连接
                yield "event: hello\ndata: {}\n\n"
                while True:
                    try:
                        evt = q.get(timeout=15)
                        yield "event: log\ndata: " + json.dumps(evt, ensure_ascii=False) + "\n\n"
                    except queue.Empty:
                        # 心跳，避免代理切断
                        yield ": keep-alive\n\n"
            finally:
                bus.unsubscribe(q)

        resp = Response(gen(), mimetype="text/event-stream")
        resp.headers["Cache-Control"] = "no-cache, no-transform"
        resp.headers["X-Accel-Buffering"] = "no"
        return resp

    @app.route(f"{DASHBOARD_PREFIX}/logs", methods=["GET"])
    def dashboard_logs():
        limit = int(request.args.get("limit", "100"))
        path_prefix = request.args.get("pathPrefix") or None
        agent_id = request.args.get("agentId") or None
        before_id = request.args.get("beforeId")
        before_id_int = int(before_id) if before_id and before_id.isdigit() else None
        rows = db.fetch_request_logs(
            limit=limit,
            path_prefix=path_prefix,
            agent_id=agent_id,
            before_id=before_id_int,
        )
        return jsonify({"total": len(rows), "logs": rows})

    @app.route(f"{DASHBOARD_PREFIX}/clear", methods=["POST"])
    def dashboard_clear():
        body = request.get_json(silent=True) or {}
        before_days = body.get("beforeDays")
        deleted = db.clear_request_logs(int(before_days) if before_days is not None else None)
        return jsonify({"deleted": deleted})

    @app.route(f"{DASHBOARD_PREFIX}/summary", methods=["GET"])
    def dashboard_summary():
        # 最近 100 条做轻量汇总
        rows = db.fetch_request_logs(limit=100)
        total = len(rows)
        ok = sum(1 for r in rows if 200 <= r["status_code"] < 400)
        errors = total - ok
        avg_ms = round(sum(r["elapsed_ms"] for r in rows) / total) if total else 0
        # search 命中率（只看 search 类路径）
        search_rows = [r for r in rows if "/search" in r["path"] or "/retrieve" in r["path"] or r["path"] == "/" or "/vapi" in r["path"]]
        return jsonify({
            "total": total,
            "ok": ok,
            "errors": errors,
            "avgElapsedMs": avg_ms,
            "searchRequests": len(search_rows),
        })

    @app.route(f"{DASHBOARD_PREFIX}/agents", methods=["GET"])
    def dashboard_agents():
        return jsonify({"agents": db.list_agents()})


# ────────────────── 工具函数 ──────────────────

def _truncate_text(text: str, max_len: int) -> str:
    if not text:
        return ""
    if len(text) <= max_len:
        return text
    return text[:max_len] + f"\n...[truncated, original {len(text)} chars]"


def _extract_error_msg(text: str) -> Optional[str]:
    if not text:
        return None
    try:
        data = json.loads(text)
        if isinstance(data, dict) and "error" in data:
            return str(data["error"])
    except Exception:
        return text[:200]
    return None


def _now_str() -> str:
    from datetime import datetime
    return datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")


def _request_port() -> Optional[int]:
    raw = request.environ.get("SERVER_PORT")
    if raw:
        try:
            return int(raw)
        except (TypeError, ValueError):
            return None
    host = request.host.split(":")[-1]
    try:
        return int(host)
    except (TypeError, ValueError):
        return None
