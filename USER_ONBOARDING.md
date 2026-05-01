# 用户上线操作手册：从注册到 VAPI 接入

> 本文回答:**已经鉴权过的合法用户进来,有几个 agent,怎么把他的文件接入这个 RAG 服务?**
> 用 `log.txt` 里那种 VAPI 请求打过来时,服务怎么把它路由到正确用户的知识库?

## 0. 先理清几个概念

| 概念 | 是什么 | 在数据库里 |
|---|---|---|
| `user_id` | 一个**自然人/公司**,知识库的拥有者 | `users.id`(自增整数) |
| `username` | `user_id` 对应的可读名字(由你提供) | `users.username`(唯一字符串) |
| `agent_id` | 一个**机器人实例**的唯一标识。**强烈建议直接使用 VAPI 的 `assistant.id`** | `agents.id`(字符串主键) |
| `apiKey` | 选填。如果一个 agent 设置了 apiKey,后续每次请求都必须带匹配的 apiKey 才能放行 | `agents.api_key` |

对应关系:**1 个 user → N 个 agent → 1 个共享的知识库**(同一个 user 的所有 agent 共享这个用户的知识库)。

---

## 1. 注册一个新用户和他的多个 agent

假设 Allen 是新进来的用户,他有两个 VAPI assistant,id 分别是
`870ddbdd-dc7d-4eda-b699-9ef0bef2c3db` 和 `aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee`。

### 1.1 第一步:注册用户

```bash
curl -X POST http://127.0.0.1:8080/internal/users \
  -H "Content-Type: application/json" \
  -d '{"username":"allen", "userId": 1024}'
```

快速挂载测试用户和一个测试agent：
curl.exe -X POST http://127.0.0.1:8080/internal/agents -H "Content-Type: application/json" -d "{\"agentId\":\"31dcabbd-5e42-4a67-9865-e278781985df\",\"userId\":1024,\"username\":\"allen\",\"name\":\"allen_kb\"}"

返回:

```json
{ "user_id": 2, "username": "allen", "created": true }
```

记下 `user_id=2`。如果再调一次相同 username,会返回 `created=false` 但同样给回 `user_id`(幂等)。

### 1.2 第二步:为他注册第一个 agent

```bash
curl -X POST http://127.0.0.1:8080/internal/agents -H "Content-Type: application/json" -d "{\"agentId\":\"870ddbdd-dc7d-4eda-b699-9ef0bef2c3db\",\"userId\":3,\"name\":\"allen_knowledgebase_test\"}"
```

返回:

```json
{
  "agent_id": "870ddbdd-dc7d-4eda-b699-9ef0bef2c3db",
  "user_id":  3,
  "name":     "allen_knowledgebase_test",
  "enabled":  true,
  "has_api_key": false,
  "created":  true
}
```

**关键点**:`agentId` 直接填 VAPI 的 `assistant.id`。这样 VAPI 把请求打过来时,服务从 `message.assistant.id` 就能精准识别这是哪个 agent、属于哪个 user。

### 1.3 第三步:再注册第二个 agent(同一个用户)

```bash
curl -X POST http://127.0.0.1:8080/internal/agents \
  -H "Content-Type: application/json" \
  -d '{
    "agentId": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
    "userId":  2,
    "name":    "allen_assistant_2"
  }'
```

这两个 agent **共用** Allen 名下的同一份知识库。

### 1.4 可选:给某个 agent 加 apiKey 保护

```bash
curl -X POST http://127.0.0.1:8080/internal/agents \
  -H "Content-Type: application/json" \
  -d '{
    "agentId": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
    "userId":  2,
    "apiKey":  "shh-secret-token-123"
  }'
```

(同一个 agentId 重复调用是 upsert,会更新字段。)

加了之后,后续任何对该 agent 的业务请求都必须带 `apiKey` 字段才能放行,否则返回 401。
**VAPI 默认请求里没有 apiKey 字段**——如果要给 VAPI 用的 agent 加 apiKey,需要让 VAPI 在 tool 配置里把 apiKey 塞进 header `X-Api-Key`(服务支持读取这个 header)。

### 1.5 看看注册成果

```bash
curl http://127.0.0.1:8080/internal/users   # 列出所有 user
curl http://127.0.0.1:8080/internal/agents  # 列出所有 agent
```

---

## 2. 给该用户的知识库上传文件

文件可以通过两种方式入库,**两种方式效果完全相同**——都是按 user_id 隔离写入。

### 2.1 方式 A:JSON 内容直接入库(推荐,简单)

```bash
curl -X POST http://127.0.0.1:8080/internal/kb/add \
  -H "Content-Type: application/json" \
  -d '{
    "agentId":  "870ddbdd-dc7d-4eda-b699-9ef0bef2c3db",
    "filename": "dinosaurs.md",
    "content":  "# Dinosaur Extinction\n\nDinosaurs went extinct approximately 66 million years ago at the end of the Cretaceous period. The leading theory is the Chicxulub asteroid impact in present-day Mexico."
  }'
```

返回:

```json
{
  "success":      true,
  "filename":     "dinosaurs.md",
  "fileId":       3,
  "chunkCount":   1,
  "totalVectors": 71
}
```

**注意**:这里我用的是 agent A 的 id,但写入的其实是**Allen(`user_id=2`)的知识库**。换句话说,即使后续 agent B 的请求过来,它也能检索到这个文件——因为它们共享同一个 user 的知识库。

### 2.2 方式 B:multipart 文件上传

```bash
curl -X POST http://127.0.0.1:8080/files/upload \
  -F "agentId=870ddbdd-dc7d-4eda-b699-9ef0bef2c3db" \
  -F "file=@/path/to/your/document.md"
```

### 2.3 方式 C(批量):用 ingest.py 脚本

```bash
INGEST_AGENT_ID=870ddbdd-dc7d-4eda-b699-9ef0bef2c3db \
INGEST_API_KEY="" \
python ingest.py path/to/doc_dir
```

会把目录下所有 `.md` 一次性入库。

### 2.4 在 Dashboard 上看到刚才的请求

打开 `http://127.0.0.1:8080/__dashboard`,过滤路径选 `/internal/`——刚才所有的注册和上传请求都会有一行,点进去能看到完整的 request body 和 response。

### 2.5 列出当前用户的所有文件

```bash
curl "http://127.0.0.1:8080/internal/kb/files?agentId=870ddbdd-dc7d-4eda-b699-9ef0bef2c3db"
```

---

## 3. VAPI 真实请求过来时,服务怎么处理?

这是你 `log.txt` 里那种请求。它的关键结构:

```json
POST /
Content-Type: application/json
{
  "message": {
    "type": "tool-calls",
    "toolCalls": [
      {
        "id": "call_iEZXddAdBI7yxHBRV1pbTtvH",
        "function": {
          "name": "retrieve_answer_context",
          "arguments": { "query": "When did dinosaurs go extinct?" }
        }
      }
    ],
    "assistant": {
      "id": "870ddbdd-dc7d-4eda-b699-9ef0bef2c3db",
      "name": "allen_knowledgebase_test"
    }
  }
}
```

**注意**:这里没有 `agentId` / `apiKey` 字段——VAPI 不会主动给我们这俩。但**有** `message.assistant.id`。

服务现在的处理逻辑(`server.py` 中的 `_extract_agent_id_from_vapi`):

1. 优先看 body 里有没有 `agentId` 字段
2. **没有的话,回退去读 `message.assistant.id`** ← 关键
3. 还是没有 → 401 拒绝

所以只要你**在第 1.2 步把 VAPI assistant.id 注册成 agent_id**,VAPI 请求来到 `POST /` 时,服务就会:

1. 从 `message.assistant.id` 拿到 `870ddbdd-...`
2. `resolve_user_id` 把它解析成 `user_id=2`
3. 从 `message.toolCalls[0].function.arguments.query` 拿到 query
4. 在 `user_id=2` 的知识库里检索
5. 把结果按 VAPI 期望的格式(`{"results": [{"toolCallId": "...", "result": "..."}]}`)返回

我用你的 log.txt 全字段做了端到端验证,响应是这样的:

```json
{
  "results": [
    {
      "toolCallId": "call_iEZXddAdBI7yxHBRV1pbTtvH",
      "result": "[Source: dinosaurs.md | Similarity: 0.999]\n# Dinosaur Extinction\n\nDinosaurs went extinct approximately 66 million years ago, at the end of the Cretaceous period. The leading theory is the Chicxulub asteroid impact in present-day Mexico."
    }
  ]
}
```

VAPI 拿到这个 `result` 字符串后,就把它喂给 GPT 作为 tool 调用结果,生成最终回答给用户。

---

## 4. 完整最小工作流(一份能直接跑的脚本)

把下面这段保存为 `onboard_allen.sh` 然后执行:

```bash
#!/usr/bin/env bash
set -e
BASE="http://127.0.0.1:8080"
ASSISTANT_ID="870ddbdd-dc7d-4eda-b699-9ef0bef2c3db"

echo "1) 注册用户 allen"
USER_RESP=$(curl -s -X POST "$BASE/internal/users" \
  -H "Content-Type: application/json" \
  -d '{"username":"allen"}')
echo "$USER_RESP"
USER_ID=$(echo "$USER_RESP" | python -c "import sys,json;print(json.load(sys.stdin)['user_id'])")

echo "2) 注册 agent (= VAPI assistant.id)"
curl -s -X POST "$BASE/internal/agents" \
  -H "Content-Type: application/json" \
  -d "{\"agentId\":\"$ASSISTANT_ID\",\"userId\":$USER_ID,\"name\":\"allen_kb_test\"}"
echo

echo "3) 上传知识文件"
curl -s -X POST "$BASE/internal/kb/add" \
  -H "Content-Type: application/json" \
  -d "{
    \"agentId\":\"$ASSISTANT_ID\",
    \"filename\":\"dinosaurs.md\",
    \"content\":\"# Dinosaur Extinction\n\nDinosaurs went extinct approximately 66 million years ago.\"
  }"
echo

echo "4) 验证:模拟 VAPI 请求"
curl -s -X POST "$BASE/" \
  -H "Content-Type: application/json" \
  -d "{
    \"message\":{
      \"type\":\"tool-calls\",
      \"toolCalls\":[{
        \"id\":\"call_test\",
        \"function\":{
          \"name\":\"retrieve_answer_context\",
          \"arguments\":{\"query\":\"When did dinosaurs go extinct?\"}
        }
      }],
      \"assistant\":{\"id\":\"$ASSISTANT_ID\",\"name\":\"allen_kb_test\"}
    }
  }"
echo
```

跑一遍,你会看到 step 4 返回包含"66 million years ago"——服务已经能正确处理 VAPI 请求了。

---

## 5. VAPI 那一头怎么配?

在 VAPI Dashboard 的 Tool 设置里:

- **Server URL**: `https://<你的公网域名或 ngrok 地址>/`
  (注意:就是根路径 `/`,不是 `/test/vapi`)
- **Tool name**: `retrieve_answer_context`(VAPI 会把它放在 toolCalls[0].function.name)
- 不需要在 VAPI 里配置 `agentId`——VAPI 会自动把 `message.assistant.id` 带上,服务自己识别

如果你用 ngrok 暴露,记得在服务里把测试端口转出去,而不是把内部端口暴露:

```bash
# 推荐:把测试端口暴露给 VAPI
ngrok http 18080

# 然后 VAPI Server URL 设为 https://xxx.ngrok-free.dev/test/vapi
# 或者(也支持) https://xxx.ngrok-free.dev/
```

`/test/vapi` 和 `/` 都能处理 VAPI 请求,**两者都从 `message.assistant.id` 自动识别 agent**。区别:`/test/vapi` 在测试端口允许访问(对外),`/` 在所有端口都允许。

---

## 6. 排错速查

| 现象 | 原因 | 解决 |
|---|---|---|
| `401 unknown agentId: <uuid>` | 这个 assistant.id 没在系统里注册过 | 走第 1.2 步注册 |
| `401 agent disabled` | agent 被关了 | 重新调 `/internal/agents` 把 `enabled` 设为 true |
| `401 apiKey mismatch` | agent 在 DB 里有 apiKey,但请求没带或带错 | 要么在请求里加 `apiKey`/`X-Api-Key`,要么把 agent 的 apiKey 清空 |
| 命中数 0,被记成漏问 | 文件还没上传,或相似度阈值过高 | 先 add 文件,或把 `SIMILARITY_THRESHOLD` 调低 |
| Dashboard 看不到 VAPI 请求 | VAPI 打到了测试端口(18080)而非主端口 | Dashboard 只在主端口暴露;若需观察测试端口流量,把 Dashboard 也暴露到测试端口(改 PortAccessFilter) |

---

## 7. 接口速查表(本次新增)

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/internal/users` | 注册用户 `{"username":"..."}` |
| `GET`  | `/internal/users` | 列出所有用户(含 agent 数和文件数) |
| `POST` | `/internal/agents` | 注册/更新 agent `{"agentId","userId","name?","apiKey?","enabled?"}` |
| `GET`  | `/internal/agents` | 列出所有 agent |
| `DELETE` | `/internal/agents/<agentId>` | 删除某 agent(知识库不会被动) |

业务路径(已有,不变):

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/internal/kb/add` | 给 user 上传知识 |
| `POST` | `/internal/kb/delete` | 删除某文件 |
| `POST` | `/internal/kb/search` | 检索 |
| `POST` | `/` 或 `/test/vapi` | VAPI 兼容入口 |
