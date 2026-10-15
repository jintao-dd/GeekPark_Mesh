# Mesh 对外只读召回 API / MCP

> 更新：2026-10-15  
> 给**对方自己的 AI**（Cursor / Claude / ChatGPT / 自建 Agent）用。  
> Mesh：**意图理解 + 混检召回（周报 RAG + CRM）→ 材料包**。  
> 对方 AI：**分析与成文**。  
> **发给合作方的使用说明：** [`MESH_OPEN_MCP_USAGE.md`](./MESH_OPEN_MCP_USAGE.md)

---

## 0. 当前状态（运维）

| 项 | 状态 |
|----|------|
| 代码 | 已上线 tmesh / prod（路由 `/api/v1/open/*`） |
| 开关 | **未配 `MESH_OPEN_API_KEYS` → 一律 `503 open API disabled`** |
| 启用 | 在对应环境 `.env` 写入 key 后 **recreate** web+worker |
| 入口 | prod `https://mesh.geekpark.ai` · tmesh `https://tmesh.geekpark.net` |

探活（有 key 后）：

```bash
curl -s https://mesh.geekpark.ai/api/v1/open/health \
  -H "Authorization: Bearer <key>"
# → {"ok":true,"service":"mesh-open-recall","principal":"<label>","mode":"recall_only"}
```

---

## 1. 产品定位

```
外部用户在自己的 AI 里提问
  → 对方 AI 调我们的 REST / MCP
  → Mesh：意图（ask_engine.prepare）+ 混检召回
  → 返回 materials[]（不成文）
  → 对方 AI 自己写成回答
```

| 环节 | 谁做 |
|------|------|
| 用户提问入口 | 对方 AI |
| 意图理解 | **Mesh** |
| 混检召回 | **Mesh**（周报侧 + CRM） |
| 成文 / 表述 | 对方 AI |

**本接口不做：** Mouth 成文、飞书写入、Publish、飞书 Hands、代答官方口径。

> 勿与内部「飞书 Hands MCP」混淆：那是 Colleague Agent 的飞书手脚；本文件是**对外只读召回**。

### 1.1 召回范围

| 源 | 内容 | 默认 |
|----|------|------|
| 周报 hybrid | FTS + item_facts + 可选向量（`ask_engine.prepare`） | 开；仅 **Published** 时间窗 |
| CRM | `crm.search`（Takes / 人 / 公司等） | 开（`include_crm=true`）；库空则 `sources.crm_meta.skipped` |
| 飞书 Hands | 群聊 / 日历 / 文档… | **无** |
| 成文 | Mouth | **无** |

`materials[]` 每条带 `source`：`weekly` | `crm`。  
预算约 **周报 2/3 + CRM 1/3**，总条数 ≤ `top_k`（默认 100）。  
限流：Open Key 默认约 **120/分钟**（`MESH_OPEN_API_RATE_PER_MIN`，与站内 Ask 的 40 分开）。

---

## 2. 启用与鉴权

```text
MESH_OPEN_API_KEYS=secret1:partner-a,secret2:partner-b
MESH_BASE_URL=https://mesh.geekpark.ai
```

- 逗号分隔；`secret:label` 的 label 进审计字段 `principal`；可只写 `secret`
- Header（二选一）：
  - `Authorization: Bearer <secret>`
  - `X-Mesh-Api-Key: <secret>`
- 错 / 缺 key → `401`；未配置任何 key → `503`
- 限流：与 Ask 共用滑动窗口（`MESH_ASK_RATE_PER_MIN`，默认约 40/分钟/key，桶名 `open:<key_id>`）

---

## 3. 主入口（推荐）

### 3.1 REST

`POST /api/v1/open/query`

```bash
curl -s https://mesh.geekpark.ai/api/v1/open/query \
  -H "Authorization: Bearer <key>" \
  -H "Content-Type: application/json" \
  -d '{"question":"公司最近发生了什么","include_crm":true}'
```

| 请求字段 | 说明 |
|----------|------|
| `question` / `q` / `query` | 用户原话（必填） |
| `issue_limit` | **可选**；不传 = 飞书默认（不硬锁最近 N 期）。传入则最近 N 期 Published（1～52） |
| `top_k` | **可选**；默认 `100`（飞书侧预算接近），最大 `200` |
| `slug` | 可选，锁周报单期 |
| `include_crm` | 默认 `true`；`false` 只跑周报侧 |

响应含 `scope_mode`：`feishu_default` | `latest_n` | `slug`，以及实际 `params`。

### 3.2 成功响应（形状）

| 字段 | 含义 |
|------|------|
| `ok` | `true` |
| `mode` | 固定 `intent_mixed_recall` |
| `question` / `search_q` | 原话 / 检索用问句 |
| `intent` | 规划摘要（`path` / `structured` / `crm` 子块） |
| `retrieval_mode` | 周报侧 prepare 模式 |
| `sources` | `{weekly, crm, crm_meta}` |
| `issue_window` | 本轮周报期次 |
| `n` / `materials[]` | 条数与材料 |
| `empty_hint` | 无料时的提示（**不是成文**） |
| `latency_ms` | 周报侧耗时参考 |
| `note` | 提醒调用方自行成文 |
| `principal` | REST 层附加的 key label |

**`materials[]` 字段：**

| 字段 | weekly | crm |
|------|--------|-----|
| `source` | `"weekly"` | `"crm"` |
| `source_tier` | `"published"` | 如 `"crm_prior"` |
| `id` | 可逆 doc id，可 `fetch` | 常为空（勿对 CRM 调 fetch） |
| `title` / `section` / `body` | 有 | 有（section 如 `CRM·take`） |
| `issue_slug` / `issue_label` / `url` | 有 | 多为空 / 归属文案 / 空 |
| `kind` | — | CRM 子类型 |

示例（节选）：

```json
{
  "ok": true,
  "mode": "intent_mixed_recall",
  "question": "公司最近发生了什么",
  "sources": {
    "weekly": 8,
    "crm": 2,
    "crm_meta": {"mode": "auto", "skipped": false, "error": ""}
  },
  "materials": [
    {
      "source": "weekly",
      "id": "eyJ…",
      "title": "…",
      "section": "抽取条目",
      "body": "…",
      "url": "https://mesh.geekpark.ai/2026-10-13",
      "issue_slug": "2026-10-13"
    },
    {
      "source": "crm",
      "id": "",
      "title": "…",
      "section": "CRM·take",
      "body": "…",
      "kind": "take"
    }
  ],
  "empty_hint": "",
  "note": "Materials may mix weekly RAG chunks/items and CRM hits. Compose the answer yourself; Mesh does not write the final reply."
}
```

### 3.3 MCP：`mesh_query`

远程 JSON-RPC：`POST /api/v1/open/mcp`  
协议：`initialize` / `tools/list` / `tools/call` / `ping`（`notifications/*` → `202`）

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "method": "tools/call",
  "params": {
    "name": "mesh_query",
    "arguments": {
      "question": "公司最近发生了什么",
      "include_crm": true
    }
  }
}
```

`result.content[0].text` = 上节 JSON 字符串；`isError` 表示工具层失败。

---

## 4. 接口与工具一览

### REST

| 方法 | 路径 | 用途 |
|------|------|------|
| GET | `/api/v1/open/health` | 鉴权探活（不查库） |
| GET | `/api/v1/open/issues?limit=5` | 最近 Published 期次 |
| **POST** | **`/api/v1/open/query`** | **主入口：意图 + 混检** |
| POST | `/api/v1/open/search` | 底层关键词（**仅周报 FTS**） |
| POST | `/api/v1/open/fetch` | 按 `id` 取周报正文 |
| GET | `/api/v1/open/fetch/{id}` | 同上 |
| POST | `/api/v1/open/mcp` | MCP JSON-RPC |
| GET | `/api/v1/open/mcp/tools` | 人类可读工具清单 |

### MCP tools

| Tool | 角色 |
|------|------|
| **`mesh_query`** | **主入口**：自然语言 → 意图 + 周报/CRM 材料 |
| `mesh_list_issues` | 列最近期次 |
| `mesh_search` | 关键词搜（周报） |
| `mesh_fetch` | 按 weekly `id` 取全文 |
| `mesh_health` | 探活 |

Server：`mesh-open-recall` · protocol `2024-11-05` · version `1.1.0`。

---

## 5. 对方怎么接

### 5.1 Cursor（stdio 代理，推荐给合作方）

工作目录需能 `import app`（在仓库 `mesh/` 下），或把包装进对方环境：

```json
{
  "mcpServers": {
    "mesh": {
      "command": "python",
      "args": ["-m", "app.open_api.mcp_stdio"],
      "env": {
        "MESH_OPEN_API_BASE": "https://mesh.geekpark.ai",
        "MESH_OPEN_API_KEY": "<发给对方的 key>"
      }
    }
  }
}
```

代理把 JSON-RPC 转到 `POST {BASE}/api/v1/open/mcp`。  
未设 `MESH_OPEN_API_BASE` 时走本地 DB（需本机 `MESH_OPEN_API_KEYS` + DB），一般只给内部调试。

### 5.2 纯 HTTP

对方 Agent 直接 `POST /api/v1/open/query` 即可，不必上 MCP。

---

## 6. 与飞书 Bot 的区别

| | 飞书 / Agent 问答 | 对外 Open API |
|--|-------------------|---------------|
| 入口 | 飞书私聊 / harness | 对方 AI 工具 |
| 意图 | Mesh planner | Mesh（同系 prepare） |
| 召回 | 周报 + CRM +（可能）Hands | **周报 + CRM** |
| 成文 | Mesh Mouth | **对方模型** |
| 身份 | 飞书用户 / 灰度白名单 | API Key |
| 时间窗 | 会话 / 问句 | `issue_limit` 或 `slug` |

---

## 7. 调用方约定

1. 优先 **`mesh_query` / `POST /query`**，传用户原话；少用手写关键词 `search`。  
2. 按 `materials[].source` 区分周报 / CRM；**只依据材料组织答案**。  
3. 无料时尊重 `empty_hint`，不要编造。  
4. 周报条目可用 `url` 或 `mesh_fetch(id)` 核对；**CRM 条没有可 fetch 的 id**。  
5. 重要对外结论仍人工复核（本接口不承担官方口径）。

---

## 8. 发给合作方的最小包

1. Base URL（prod 或 tmesh）  
2. 一把 `MESH_OPEN_API_KEYS` 中的 secret（及建议 label）  
3. 本文档链接或副本  
4. 建议先调：`health` → `query` 一问 → 看 `materials[].source`

---

## 9. 代码位置

| 路径 | 说明 |
|------|------|
| `app/open_api/recall.py` | `query`（混检）/ `search` / `fetch` / `list_issues` |
| `app/open_api/router.py` | FastAPI `/api/v1/open/*` |
| `app/open_api/mcp_protocol.py` | MCP JSON-RPC + tool 定义 |
| `app/open_api/mcp_stdio.py` | 本地 stdio 代理 |
| `app/open_api/keys.py` | API Key 解析 |
| `tests/test_open_api_recall.py` | 契约测试 |

内部：周报 `ask_engine.prepare`；CRM `crm_search.search_crm`；**不**调 Mouth。

---

## 10. 冒烟清单

1. `.env` 配置 `MESH_OPEN_API_KEYS`，recreate web+worker  
2. `GET /health` + Bearer → `ok: true`；未配 key → `503`；错 key → `401`  
3. `POST /query` → `mode=intent_mixed_recall`，`materials` 含 `source`  
4. 有 CRM 库时 `sources.crm` 可 > 0；无库时 `crm_meta.skipped`  
5. `POST /mcp` → `tools/list` 含 `mesh_query`；`tools/call` mesh_query 有材料或 `empty_hint`  
6. 本地：`pytest tests/test_open_api_recall.py -q`
