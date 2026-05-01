# Python RAG Knowledge Base · Windows 操作手册

> 本手册的所有 `curl` 命令都按 **Windows cmd 一行写完** 的格式写,
> **可以直接复制粘贴到 cmd 里运行**。如果你用 PowerShell,把 `curl` 替换成 `curl.exe` 即可。

---

## 0. 启动 / 停止 / 重置

### 启动

```cmd
python server.py
```

启动成功后会监听两个端口:

| 端口 | 用途 |
|---|---|
| `127.0.0.1:8080` | 内部 API + Dashboard(本机访问) |
| `0.0.0.0:18080` | VAPI 测试服务(对外,可走 ngrok) |

打开浏览器 `http://127.0.0.1:8080/__dashboard` 看实时通信。

### 停止

`Ctrl+C` 即可。如果要把对外的 ngrok 也停了,在 ngrok 终端按 `Ctrl+C`。

### 重置(清空所有用户/agents/知识库/日志)

**双击 `reset.bat`**,或在 cmd 里:

```cmd
reset.bat
```

它会:
- 删除 `index\rag_kb.sqlite*`(SQLite + WAL)
- 删除 `index\faiss.index` 和 `index\metadata.pkl`
- 删除所有 `knowledge_base\user_*\` 目录
- 删除 `logs\*.log*`
- 保留 `knowledge_base\Tractor.md` 示例文件(它会在下次启动时自动重新入库到默认演示用户)

重置时**先停掉服务**(Ctrl+C),否则文件被进程占用删不掉。重置完跑 `python server.py` 即可。

---

## 1. 用户与 Agent

### 概念

| 概念 | 是什么 |
|---|---|
| `user_id` | **整数**,知识库的拥有者。可以来自你自己的用户系统(自己指定),也可以让服务自增分配 |
| `username` | `user_id` 对应的可读名字,唯一字符串 |
| `agent_id` | **字符串**,机器人实例的唯一标识。**强烈建议用 VAPI 的 `assistant.id`** |

**关系:** 1 个 user → N 个 agent → **1 份共享知识库**(挂在 user 上)

> 这意味着同一 user 名下的所有 agent 看到的是同一份知识库。

### 1.1 注册一个用户(可指定 user_id)

```cmd
curl -X POST http://127.0.0.1:8080/internal/users -H "Content-Type: application/json" -d "{\"username\":\"allen\",\"userId\":1024}"
```

返回 `{"user_id":1024, "username":"allen", "created":true}`。

不传 `userId` 让系统自增也可以:

```cmd
curl -X POST http://127.0.0.1:8080/internal/users -H "Content-Type: application/json" -d "{\"username\":\"allen\"}"
```

### 1.2 注册一个 agent

```cmd
curl -X POST http://127.0.0.1:8080/internal/agents -H "Content-Type: application/json" -d "{\"agentId\":\"31dcabbd-5e42-4a67-9865-e278781985df\",\"userId\":1024,\"name\":\"allen_knowledgebase_test\"}"
```

`agentId` **必须等于 VAPI dashboard 里这个 assistant 的 id**。

### 1.3 查看现状

```cmd
curl http://127.0.0.1:8080/internal/users
curl http://127.0.0.1:8080/internal/agents
```

或者直接在浏览器里打开这两个 URL,会看到 JSON。

### 1.4 删除一个 agent(知识库不会丢)

```cmd
curl -X DELETE http://127.0.0.1:8080/internal/agents/31dcabbd-5e42-4a67-9865-e278781985df
```

---

## 2. 入库:**两种姿势,你自己挑**

### 姿势 A:按 user_id 入库(**不需要 agent**)

适合:你只关心是哪个 user,不关心 agent。**用法和 RESTful 一样,id 写在 URL 里。**

#### A.1 用 JSON 内容入库(短文本最简单)

```cmd
curl -X POST http://127.0.0.1:8080/internal/users/3/files -H "Content-Type: application/json" -d "{\"filename\":\"intro.md\",\"content\":\"# Hello\\n\\nThis is the body.\"}"
```

#### A.2 用文件路径入库(**Windows 上一行搞定大文件**) ⭐ 推荐

服务从指定路径自己读文件,不用你手动 escape 内容里的换行/引号/中文:

```cmd
curl -X POST http://127.0.0.1:8080/internal/users/1024/files -H "Content-Type: application/json" -d "{\"filepath\":\"C:\\\\Users\\\\Allen\\\\Desktop\\\\manual.md\"}"
```

注意:
- Windows 路径里的反斜杠在 JSON 里要写成 `\\\\`(两个 `\\`,因为 cmd 又会吃掉一层)
- 如果路径里有空格,把整个 `-d` 后面的字符串用双引号包好(这里已经是了)
- 服务会从该路径读取文件,然后 **自动用文件名作为 `filename`**(`manual.md`)
- 也可以同时传 `filename` 显式指定:`{"filepath":"...","filename":"my-name.md"}`

#### A.3 用 multipart 上传(最简单的本地文件方式)---!

```cmd
curl -X POST http://127.0.0.1:8080/internal/users/1024/files/upload -F "file=@"C:\Users\22646\Desktop\各种测试\seller说明书预处理\处理效果\LLM处理\Tractor.md""
```

`-F "file=@路径"` 是 curl 的标准 multipart 上传写法,**Windows 路径直接写反斜杠就行,不用 escape**。

#### A.4 列出 user 3 的所有文件

```cmd
curl http://127.0.0.1:8080/internal/users/3/files
```

#### A.5 删除某个文件

```cmd
curl -X DELETE http://127.0.0.1:8080/internal/users/3/files/intro.md
```

---

### 姿势 B:按 agent_id 入库(给老的接口用)

适合:你已经手里只有 agent 信息,或正在用 VAPI 端的工作流。

```cmd
curl -X POST http://127.0.0.1:8080/internal/kb/add -H "Content-Type: application/json" -d "{\"agentId\":\"31dcabbd-5e42-4a67-9865-e278781985df\",\"filename\":\"intro.md\",\"content\":\"# Hello\\n\\nbody...\"}"
```

服务会查 agent → 找到对应 user → 写入该 user 的知识库。和姿势 A **写到同一张表里**,完全等价。

---

## 3. 检索

### 内部检索(本机调用)---!

```cmd
curl -X POST http://127.0.0.1:8080/internal/kb/search -H "Content-Type: application/json" -d "{\"agentId\":\"31dcabbd-5e42-4a67-9865-e278781985df\",\"query\":\"Ride-on toy was running but suddenly stopped. What should I do?\"}"
```

curl -X POST http://127.0.0.1:8080/internal/kb/search -H "Content-Type: application/json" -d "{\"agentId\":\"31dcabbd-5e42-4a67-9865-e278781985df\",\"query\":\"Tractor suddenly stopped. What should I do?\"}"


### 模拟 VAPI 请求

VAPI 真实调用时不带 `agentId`,服务从 `message.assistant.id` 自动识别。要本地模拟一下:

```cmd
curl -X POST http://127.0.0.1:8080/ -H "Content-Type: application/json" -d "{\"message\":{\"type\":\"tool-calls\",\"toolCalls\":[{\"id\":\"call_1\",\"function\":{\"name\":\"retrieve_answer_context\",\"arguments\":{\"query\":\"What is X?\"}}}],\"assistant\":{\"id\":\"31dcabbd-5e42-4a67-9865-e278781985df\"}}}"
```

返回 VAPI 期望的格式:`{"results":[{"toolCallId":"call_1","result":"[Source: ...]\n..."}]}`

---

## 4. 端到端:从零到 VAPI 联通的完整流程(**5 行命令**)

假设你要给 user_id=3 的"Allen"设置一个 VAPI 助手,assistant.id 是 `31dcabbd-5e42-4a67-9865-e278781985df`,本地有一份手册 `C:\docs\manual.md`。

```cmd
REM 1. 启服务 (新 cmd 窗口)
python server.py

REM 2. 起 ngrok 把 18080 暴露 (另一个新 cmd 窗口)
ngrok http 18080

REM 3. 注册 user 3
curl -X POST http://127.0.0.1:8080/internal/users -H "Content-Type: application/json" -d "{\"username\":\"allen\",\"userId\":3}"

REM 4. 注册 agent (id = VAPI assistant.id)
curl -X POST http://127.0.0.1:8080/internal/agents -H "Content-Type: application/json" -d "{\"agentId\":\"31dcabbd-5e42-4a67-9865-e278781985df\",\"userId\":3,\"name\":\"allen_kb\"}"

REM 5. 给 user 3 入库
curl -X POST http://127.0.0.1:8080/internal/users/3/files -H "Content-Type: application/json" -d "{\"filepath\":\"C:\\\\docs\\\\manual.md\"}"
```

然后到 VAPI dashboard,把 retrieve_answer_context tool 的 Server URL 改成 ngrok 给的公网地址(根路径,例如 `https://your-domain.ngrok-free.app/`),保存,做一次测试通话即可。

打开 `http://127.0.0.1:8080/__dashboard` 可以实时看到每条 VAPI 请求的完整内容。

---

## 5. 接口速查表

### 用户与 Agent

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/internal/users` | 注册用户(可指定 userId) |
| `GET`  | `/internal/users` | 列出全部用户 |
| `POST` | `/internal/agents` | 注册/更新 agent |
| `GET`  | `/internal/agents` | 列出全部 agent |
| `DELETE` | `/internal/agents/<agentId>` | 删除 agent(知识库保留) |

### 按 user_id 操作知识库 ⭐ 新增

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/internal/users/<userId>/files` | 入库(JSON 体,支持 content 或 filepath) |
| `POST` | `/internal/users/<userId>/files/upload` | 入库(multipart) |
| `GET`  | `/internal/users/<userId>/files` | 列出该 user 的全部文件 |
| `DELETE` | `/internal/users/<userId>/files/<filename>` | 删除某文件 |

### 按 agent_id 操作知识库(原有,兼容)

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/internal/kb/add` | 入库 |
| `POST` | `/internal/kb/delete` | 删除文件 |
| `POST` | `/internal/kb/search` | 检索 |
| `GET`  | `/internal/kb/files` | 列文件 |

### 检索(VAPI 入口)

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/` | VAPI tool-call 入口(主端口) |
| `POST` | `/test/vapi` | VAPI 入口(测试端口,对外) |
| `POST` | `/test/search` | 标准 JSON 检索(测试端口) |

### Dashboard

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/__dashboard` | 实时 HTML 页面 |
| `GET` | `/__dashboard/logs` | 历史请求日志(JSON) |
| `POST` | `/__dashboard/clear` | 清空 request_logs |

---

## 6. Windows 特有踩坑提示

| 问题 | 原因 | 解决 |
|---|---|---|
| `curl: (3) URL using bad/illegal format` | PowerShell 把 `curl` 替换成了 `Invoke-WebRequest` | 用 `curl.exe` 而非 `curl`;或在 cmd 里运行 |
| JSON 里中文变 `?` | cmd 默认 GBP 编码 | 在 cmd 里先 `chcp 65001` 切到 UTF-8 |
| 路径里有空格 | cmd 解析问题 | 把整个 `-d` 字符串用双引号包好;路径里的反斜杠写两个 `\\\\` |
| `reset.bat` 报"无法删除" | 服务还没停 | Ctrl+C 停服务再跑 |
| ngrok 卡住 | 防火墙没放行 | Windows Defender 弹窗时点"允许" |
| 文件大于 50MB 上传失败 | Flask `MAX_CONTENT_LENGTH=50MB` 默认 | 改 `app.config["MAX_CONTENT_LENGTH"]` |
| 一行命令太长 cmd 报错 | cmd 单行限 8191 字符 | 改用 filepath 方式(姿势 A.2)或 multipart(姿势 A.3) |

---

## 7. 入库长文件的"干净"姿势

如果文件比较长(几 MB Markdown),不要试图把内容塞进 `-d` 里——cmd 行长度有限,而且 `\n` `"` 之类要 escape 很烦。**永远走 filepath 或 multipart**:

```cmd
REM 推荐:服务自己读文件
curl -X POST http://127.0.0.1:8080/internal/users/3/files -H "Content-Type: application/json" -d "{\"filepath\":\"C:\\\\path\\\\to\\\\big_doc.md\"}"

REM 或用 multipart
curl -X POST http://127.0.0.1:8080/internal/users/3/files/upload -F "file=@C:\path\to\big_doc.md"
```

两种方式服务端处理逻辑完全一样:切块 → embed → 写库 → 重建 BM25。

---

## 8. 用 Dashboard 验证你的请求

入库 / 注册 / 检索之后,打开 `http://127.0.0.1:8080/__dashboard`,你能看到:

- 顶部徽章:**total / errors / 平均耗时**
- 左侧实时流:每个请求一行,绿色 = 成功,红色 = 失败
- 路径下拉过滤:`/internal/`、`/test/`、`/`(VAPI 入口)
- 点击任意行 → 右侧显示完整 request body / response body / 耗时

这是排查问题最快的工具——比读日志快得多。