# Python RAG Knowledge Base Service · with Live Dashboard

一个完整的 Python RAG 知识库服务，能力与同仓 Java 版本对齐，并新增了一个**实时可视化 Dashboard**——所有 HTTP 请求与响应都会实时显示在浏览器里，不再依赖控制台滚动日志。

---

## ✨ 本版本新增

| 新东西 | 作用 |
|---|---|
| **`/__dashboard`** | 浏览器实时查看每一次进出请求，含 method / path / agent / 状态码 / 耗时 / 请求体 / 响应体 |
| `request_logs` 表 | 所有请求结构化存入 SQLite，可历史回溯，可按 path / agentId 过滤 |
| SSE 实时流 | 浏览器和服务器之间用 Server-Sent Events 推送，零轮询 |
| `werkzeug` 日志降级 | 控制台不再被访问日志刷屏；服务自身的关键事件仍写入 `logs/rag_server.log` |
| Dashboard 端口隔离 | Dashboard 仅在主端口暴露，**测试端口（对外）访问 `/__dashboard` 一律 403** |

---

## 1. 整体能力一览

### 1.1 多租户知识库
- 基于 `agentId → userId` 做用户级隔离。
- 同一个文件名可以在不同用户下独立存在，互不影响。
- 检索、增删文件、文件列表、漏问统计都按用户隔离。

### 1.2 Agent 鉴权
- 每次业务请求都要求携带 `agentId`。
- 如果该 agent 配置了 `apiKey`，请求时必须传入匹配的 `apiKey`。
- 默认自动初始化一个演示 agent：
  - `agentId=agent-demo-001`
  - `apiKey=test-api-key-001`

### 1.3 知识库写入与删除
- 支持通过 JSON 内容直接入库。
- 支持通过 `multipart/form-data` 上传 `.md` 文件入库。
- 写入时会自动：Markdown 切块 → 调 OpenAI Embeddings → 保存 chunk 元数据和向量 → 重建 FAISS 索引。
- 删除文件时同步删除该文件下的全部 chunk。

### 1.4 检索能力
- 用户隔离的向量检索；支持 `threshold` 相似度阈值；支持 `topN` 返回数量控制。
- 保留 BM25 + Dense + RRF 组合检索。
- 可选 reranker：默认关闭，`ENABLE_RERANKER=true` 后启用。

### 1.5 漏问记录
- 当返回结果数 `< MISS_MIN_HIT_COUNT` 时，自动记录"未命中问题"（含原文 + embedding）。
- **始终写入**，不依赖统计开关。

### 1.6 查询日志与统计开关
- 统计开关支持两级覆盖：`AGENT` > `USER` > 全局环境变量 `STATS_ENABLED`。
- 查询日志只有在开关开启时才写入。

### 1.7 漏问聚类报告
- K-Means++ 聚类未命中问题向量，按簇大小排序。
- 报告包含总样本数、聚类数、未命中率、每个聚类的样例问题。

### 1.8 双端口
- 主端口 `MAIN_PORT`（默认 8080，绑定 `127.0.0.1`）：内部接入 + Dashboard。
- 测试端口 `TEST_PORT`（默认 18080，绑定 `0.0.0.0`）：仅 `/test/**`、`/health`。

### 1.9 VAPI 兼容
- 支持 `/test/vapi`，也保留旧 Python 版 `POST /` 兼容入口。

### 1.10 持久化
- SQLite：`index/rag_kb.sqlite`（chunks / 漏问 / 查询日志 / 请求日志 / 统计开关）
- FAISS 索引：`index/faiss.index` + `index/metadata.pkl`
- 用户原始 Markdown：`knowledge_base/user_<userId>/`
- 文件日志：`logs/rag_server.log`（按天滚动，保留 90 天）

---

## 2. 目录结构

```text
python_kb/
├── server.py                ← 主入口（Flask + 双端口 + Dashboard 注册）
├── dashboard.py             ← SSE 总线 + Dashboard 路由
├── templates/
│   └── dashboard.html       ← 单页 Dashboard
├── storage.py               ← SQLite ORM-lite（含 request_logs 新表）
├── vector_store.py          ← FAISS + OpenAI Embeddings
├── kb_manager.py            ← Add / Delete / list / 切块入库
├── retriever.py             ← BM25 + Dense + RRF + 可选 Reranker
├── stats_service.py         ← 统计开关 + K-Means++ 聚类报告 + 漏问清理
├── chunker.py               ← Markdown 智能切块（保留表格）
├── ingest.py                ← 批量入库 CLI
├── request_demo.py          ← VAPI 风格请求脚本
├── benchmark.py             ← 简单压测脚本
├── Questions.txt            ← 示例查询
├── knowledge_base/          ← 用户知识库（user_<id>/*.md）
├── index/                   ← SQLite + FAISS 持久化目录
├── logs/                    ← 日志目录
├── requirements.txt
└── .env.example
```

---

## 3. 环境要求

- Python 3.9+
- 一个有效的 OpenAI API Key

```bash
pip install -r requirements.txt
cp .env.example .env   # 然后编辑填上 OPENAI_API_KEY
```

> 如果**不需要 Reranker**，可以从 requirements 中删除 `sentence-transformers` 这一行——它体积大且会下载模型缓存。

---

## 4. 启动

```bash
python server.py
```

启动成功后控制台会输出（举例）：

```
... starting test server on http://0.0.0.0:18080
... starting main server on http://127.0.0.1:8080
... dashboard available at http://127.0.0.1:8080/__dashboard
```

**打开浏览器访问 [http://127.0.0.1:8080/__dashboard](http://127.0.0.1:8080/__dashboard) 即可看到实时通信界面。**

---

## 5. 🌐 使用 Dashboard

| 区域 | 作用 |
|---|---|
| 顶部徽章 | live/disconnected 状态、最近 100 条的 total / errors / 平均耗时 |
| 左侧实时流 | 每条请求一行，颜色编码 method 与 status；新请求会闪一下并自动滚到顶部 |
| 路径过滤下拉 | `/internal/*`、`/test/*`、`/files`、`/health`、`/`（VAPI 入口）一键筛选 |
| `agentId` 过滤 | 输入精确 agent_id 查看该 agent 的全部历史 |
| 右侧详情面板 | 点击左侧任意一行 → 显示该请求的完整 request_body / response_body / 错误 |
| **复制 JSON** 按钮 | 把当前选中条目原文复制到剪贴板，方便丢进 Postman 重放 |
| **清空** 按钮 | 清空 `request_logs` 表（不会动业务数据） |

> Dashboard 的所有 API 路径都以 `/__dashboard` 为前缀，**不会出现在自身的请求流里**——避免无限刷新。

### Dashboard 提供的内部 API（如需自动化）

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET`  | `/__dashboard` | HTML 页面 |
| `GET`  | `/__dashboard/stream` | SSE 实时流（`event: log` 推 JSON） |
| `GET`  | `/__dashboard/logs?limit=200&pathPrefix=/test/&agentId=...&beforeId=...` | 翻页历史 |
| `POST` | `/__dashboard/clear` | `{"beforeDays": 7}` 清理 7 天前；省略字段则清全部 |
| `GET`  | `/__dashboard/summary` | 顶部徽章用的汇总数据 |
| `GET`  | `/__dashboard/agents` | agent 下拉用 |

---

## 6. 测试服务、对接现有项目

### 6.1 内部接入（默认场景）

如果你的业务系统跑在同一台机器，直接调用：

```bash
curl -s -X POST http://127.0.0.1:8080/internal/kb/search \
  -H "Content-Type: application/json" \
  -d '{
    "agentId": "agent-demo-001",
    "apiKey":  "test-api-key-001",
    "query":   "拖拉机的最大马力是多少？"
  }'
```

### 6.2 对外测试服务（联调时打开）

```bash
curl -s -X POST http://<服务器IP>:18080/test/search \
  -H "Content-Type: application/json" \
  -d '{ "agentId":"agent-demo-001", "apiKey":"test-api-key-001", "query":"..." }'
```

测试端口默认禁用 `/internal/**` 与 `/__dashboard`：

```bash
curl -i http://<服务器IP>:18080/internal/kb/files?agentId=...
# HTTP/1.1 403 Forbidden
# {"error":"forbidden on test port"}
```

### 6.3 VAPI 兼容入口

```bash
curl -X POST http://127.0.0.1:18080/test/vapi \
  -H "Content-Type: application/json" \
  -H "X-Agent-Id: agent-demo-001" \
  -H "X-Api-Key: test-api-key-001" \
  -d '{
    "message": {
      "toolCalls": [
        {"id": "call_001", "function": {"arguments": {"query": "..."}}}
      ]
    }
  }'
```

---

## 7. 接口总览

### 7.1 内部 API（主端口）

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/internal/kb/add` | 直接 JSON 内容入库 |
| `POST` | `/internal/kb/delete` | 删除某文件 |
| `POST` | `/internal/kb/search` | 检索 |
| `GET`  | `/internal/kb/files` | 文件列表 |
| `POST` | `/internal/stats/toggle` | 开/关统计 |
| `GET`  | `/internal/stats/report` | 漏问聚类报告 |

### 7.2 测试 API（测试端口）

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/test/search` | 标准搜索 |
| `POST` | `/test/vapi` | VAPI 兼容 |
| `GET`  | `/health` | 健康检查 |

### 7.3 旧 Python 版兼容（主端口）

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST`   | `/` | VAPI 兼容 |
| `POST`   | `/retrieve` | 标准检索 |
| `GET`    | `/files` | 列表 |
| `POST`   | `/files/upload` | 文件上传 |
| `DELETE` | `/files/<filename>` | 删除文件 |
| `GET`    | `/health` | 健康检查 |

---

## 8. 测试 / 调试常用动作

### 8.1 批量入库示例 Markdown

```bash
python ingest.py                            # 默认导入 knowledge_base/*.md 到默认 agent
python ingest.py knowledge_base/Tractor.md  # 单文件
python ingest.py path/to/dir                # 整个目录
INGEST_AGENT_ID=xx INGEST_API_KEY=yy python ingest.py   # 写入指定 agent
```

### 8.2 用 Questions.txt 跑一轮请求

```bash
python request_demo.py --url http://127.0.0.1:18080/test/vapi
```

跑的同时把 Dashboard 打开，可以看到每条请求依次进来的全过程。

### 8.3 简单压测

```bash
python benchmark.py --questions Questions.txt --runs 3
```

### 8.4 健康检查

```bash
curl -s http://127.0.0.1:8080/health | python -m json.tool
```

输出包含 dashboard 链接、向量总数、文件总数、agent 总数。

### 8.5 查看 / 过滤 / 清理请求日志

```bash
# 看最近 50 条
curl -s 'http://127.0.0.1:8080/__dashboard/logs?limit=50' | python -m json.tool

# 只看 /test 路径
curl -s 'http://127.0.0.1:8080/__dashboard/logs?pathPrefix=/test/' | python -m json.tool

# 清掉 7 天前的请求日志
curl -s -X POST http://127.0.0.1:8080/__dashboard/clear \
  -H "Content-Type: application/json" -d '{"beforeDays":7}'
```

---

## 9. 常用配置项（`.env`）

| 环境变量 | 默认值 | 说明 |
|---|---:|---|
| `OPENAI_API_KEY` | _（必填）_ | 向量化所需 |
| `HOST` / `PORT` | `127.0.0.1` / `8080` | 主服务（内部 + Dashboard） |
| `TEST_SERVER_ENABLED` | `true` | 是否启用测试服务 |
| `TEST_HOST` / `TEST_PORT` | `0.0.0.0` / `18080` | 测试服务绑定 |
| `RETURN_TOP_N` | `5` | 默认返回数量 |
| `SIMILARITY_THRESHOLD` | `0.70` | 相似度阈值 |
| `TIMEOUT_S` | `15` | 检索超时（秒） |
| `MISS_MIN_HIT_COUNT` | `1` | 命中判定阈值 |
| `MISS_RETAIN_DAYS` | `90` | 漏问保留天数 |
| `STATS_ENABLED` | `false` | 全局统计默认开关 |
| `CLUSTER_COUNT` | `10` | K-Means 簇数 |
| `SAMPLES_PER_CLUSTER` | `5` | 每簇展示样本数 |
| `MIN_CLUSTER_SAMPLES` | `20` | 触发聚类的最小样本数 |
| `ENABLE_RERANKER` | `false` | 是否启用 reranker |
| `DEFAULT_AGENT_ID` | `agent-demo-001` | 默认演示 agentId |
| `DEFAULT_API_KEY` | `test-api-key-001` | 默认演示 apiKey |

---

## 10. 设计取舍

- **SSE 而不是 WebSocket**：单向推送够用，部署简单，反向代理友好。
- **请求体 / 响应体截断为 16KB**：避免大 JSON 拖垮 SQLite 与浏览器。被截断时尾部会留 `...[truncated, original N chars]`。
- **Dashboard 仅在主端口**：因为 dashboard 也能反查 agent 列表、明文请求体——不能让外网拿到。如果你愿意承担风险，可以把 `restrict_routes_by_port` 中对 `/__dashboard` 的 403 判断去掉。
- **werkzeug 日志降级 WARNING**：早期会发现"控制台被刷屏"是因为 werkzeug 默认每条请求打一行 access log，和 Dashboard 重复了。我们保留**业务关键事件**（启动、迁移、检索摘要、漏问、清理）写入 `logs/rag_server.log`，控制台只看到这些。

---

## 11. 与 Java 版的能力对照

| 能力 | Java 版 | 本 Python 版 |
|---|---|---|
| 多租户隔离 | ✅ | ✅ |
| `agentId` / `apiKey` 鉴权 | ✅ | ✅ |
| 内部 / 测试双端口 | ✅ Tomcat Connector | ✅ Werkzeug ServerThread |
| Add / Delete / Search | ✅ | ✅ |
| 阈值 + TopN | ✅ | ✅ |
| 漏问记录（含 embedding） | ✅ | ✅ |
| 统计开关 USER / AGENT | ✅ | ✅ |
| 聚类报告 | ✅ Apache Commons Math | ✅ NumPy K-Means++ |
| VAPI 兼容 | ✅ | ✅ |
| 文件级日志 + 自动清理 | ✅ | ✅ |
| **可视化 Dashboard** | ❌（Java 版未实现） | ✅ |

---

## 12. 已知说明

- 第一次写入 / 检索时要请求 OpenAI Embeddings，受网络影响，可能需要几秒。
- 启用 reranker 时，本地若无模型缓存，首次启动会下载 ~1GB 模型。
- 没有提供"新增 agent" 的管理 API；如需新增 agent，可直接 `sqlite3 index/rag_kb.sqlite` 往 `users` / `agents` 表写一行。
