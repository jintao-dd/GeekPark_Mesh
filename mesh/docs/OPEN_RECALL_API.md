# Mesh 对外只读召回 API / MCP

> 给**对方自己的 AI 工具**（Cursor、Claude、ChatGPT 等）用。  
> Mesh 负责：**意图理解 + 混检召回（周报 RAG + CRM）→ 返回材料包**。  
> 对方 AI 负责：**分析与成文**。

---

## 1. 产品定位

```
外部用户在自己的 AI 里提问
  → 对方 AI 调用我们的 API / MCP 工具
  → 我们理解意图
  → 我们做混检召回（周报切片/条目 + CRM）
  → 返回材料包（不成文）
  → 对方 AI 自己写成回答
```

| 环节 | 谁做 |
|------|------|
| 用户提问入口 | 对方 AI |
| 意图理解 | **Mesh** |
| 混检召回 | **Mesh**（周报侧 + CRM） |
| 成文 / 表述 | 对方 AI |

**不做（本接口）：** Mouth 成文、飞书写入、Publish、飞书 Hands、代答官方口径。

### 1.1 召回范围（混检材料包）

| 源 | 内容 | Open API |
|----|------|----------|
| 周报侧 hybrid | FTS + item_facts（条目/切片）+ 可选向量 | **默认开**（`ask_engine.prepare`） |
| CRM | `crm.search`（Takes / 人 / 公司等） | **默认开**（`include_crm=true`；库空则跳过） |
| 飞书 Hands 等 | 群聊/日历等 | **暂无** |
| 成文 | Mouth | **无**（对方 AI） |

每条 `materials[]` 带 `source`：`weekly` | `crm`。  
响应里 `sources` 汇总两路条数。可用 `include_crm=false` 只跑周报侧。

---

## 2. 启用条件

环境变量（未配置则接口返回 `503`）：

```text
MESH_OPEN_API_KEYS=secret1:partner-a,secret2:partner-b
```

- 逗号分隔多把 key  
- `secret:label` 中 label 用于审计展示；可只写 `secret`  
- 鉴权 Header（二选一）：
  - `Authorization: Bearer <secret>`
  - `X-Mesh-Api-Key: <secret>`

建议同时确认：

```text
MESH_BASE_URL=https://mesh.geekpark.ai   # 周报材料 url 前缀
```

限流：与 Ask 共用滑动窗口（`MESH_ASK_RATE_PER_MIN`，默认约 40/分钟/key）。

---

## 3. 主入口（推荐）

### REST

`POST /api/v1/open/query`

```bash
curl -s https://mesh.geekpark.ai/api/v1/open/query \
  -H "Authorization: Bearer <key>" \
  -H "Content-Type: application/json" \
  -d '{"question":"公司最近发生了什么","issue_limit":2,"top_k":12,"include_crm":true}'
```

| 字段 | 说明 |
|------|------|
| `question` / `q` / `query` | 用户原话（自然语言） |
| `issue_limit` | 周报：最近 N 期，默认 `2`，最大 `8` |
| `top_k` | 材料总条数上限（周报+CRM），默认 `12`，最大 `40` |
| `slug` | 可选，限制周报单期 |
| `include_crm` | 默认 `true`；`false` 则不跑 CRM |

成功时关键字段：

| 字段 | 含义 |
|------|------|
| `mode` | `intent_mixed_recall` |
| `intent` | 规划摘要（含 `crm` 子块） |
| `sources` | `{weekly, crm, crm_meta}` |
| `materials[]` | `source` / `id` / `title` / `section` / `body` / `url` … |
| `empty_hint` | 无料提示（非成文） |
| `note` | 提醒调用方自行成文 |

### MCP 工具

远程 JSON-RPC：`POST /api/v1/open/mcp`

**主工具：`mesh_query`**

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "method": "tools/call",
  "params": {
    "name": "mesh_query",
    "arguments": {
      "question": "公司最近发生了什么",
      "issue_limit": 2,
      "top_k": 12,
      "include_crm": true
    }
  }
}
```

工具结果里的 `content[0].text` 为上述 JSON 字符串。

---

## 4. 全部接口一览

### REST

| 方法 | 路径 | 用途 |
|------|------|------|
| GET | `/api/v1/open/health` | 鉴权探活 |
| GET | `/api/v1/open/issues?limit=5` | 最近已上线期次 |
| **POST** | **`/api/v1/open/query`** | **主入口：意图 + 混检材料** |
| POST | `/api/v1/open/search` | 底层关键词召回（仅周报侧） |
| POST | `/api/v1/open/fetch` | 按 `id` 取周报单条正文 |
| GET | `/api/v1/open/fetch/{id}` | 同上 |
| POST | `/api/v1/open/mcp` | MCP JSON-RPC |
| GET | `/api/v1/open/mcp/tools` | 人类可读工具清单 |

### MCP tools

| Tool | 角色 |
|------|------|
| **`mesh_query`** | **主入口**：自然语言 → 意图 + 周报/CRM 材料 |
| `mesh_list_issues` | 列最近期次 |
| `mesh_search` | 底层关键词搜（周报） |
| `mesh_fetch` | 按 id 取周报全文 |
| `mesh_health` | 探活 |

支持方法：`initialize` / `tools/list` / `tools/call` / `ping`。

---

## 5. 对方怎么接（Cursor 示例）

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

代理转发到 `POST {BASE}/api/v1/open/mcp`。也可直接调 REST `/query`。

---

## 6. 与飞书 Bot 的区别

| | 飞书 / Agent 问答 | 对外 Open API |
|--|-------------------|---------------|
| 入口 | 飞书私聊 / harness | 对方 AI 工具 |
| 意图 | Mesh planner | Mesh（`query` / `mesh_query`） |
| 召回 | 周报 RAG + CRM +（可能）Hands | **周报 RAG + CRM**（Hands 暂无） |
| 成文 | Mesh Mouth | **对方模型** |
| 身份 | 飞书 / 登录用户 | API Key |

周报时间窗：默认最近 N 期（`issue_limit`）；`slug` 可锁单期。

---

## 7. 调用方约定

1. 优先调 **`mesh_query` / `POST /query`**，传入用户原话。  
2. 按 `materials[].source` 区分周报 / CRM，只依据材料组织答案。  
3. 材料不足时尊重 `empty_hint`，不要编造。  
4. 周报条目可用 `url` / `mesh_fetch(id)` 核对。

---

## 8. 代码位置

| 路径 | 说明 |
|------|------|
| `app/open_api/recall.py` | `query`（混检）/ `search` / `fetch` / `list_issues` |
| `app/open_api/router.py` | FastAPI 路由 |
| `app/open_api/mcp_protocol.py` | MCP JSON-RPC + tool 定义 |
| `app/open_api/mcp_stdio.py` | 本地 stdio 代理 |
| `app/open_api/keys.py` | API Key 解析 |
| `tests/test_open_api_recall.py` | 契约测试 |

内部：周报侧 `ask_engine.prepare`；CRM 侧 `crm_search.search_crm`；**不**调用 Mouth。

---

## 9. 冒烟检查清单

1. 配置 `MESH_OPEN_API_KEYS` 并重启服务  
2. `GET /api/v1/open/health` + Bearer → `ok: true`  
3. `POST /api/v1/open/query` → `mode=intent_mixed_recall`，`materials` 含 `source`  
4. 有 CRM 库时 `sources.crm` 可 > 0；无库时 `crm_meta.skipped`  
5. `tools/list` 含 `mesh_query`；错 key → `401`；未配 key → `503`
