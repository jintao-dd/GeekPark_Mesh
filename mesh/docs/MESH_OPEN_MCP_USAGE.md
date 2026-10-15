# Mesh 开放召回 MCP · 使用指南

> 给接入方（Cursor / Claude / 自建 Agent）用。  
> 你拿到：**Base URL + API Key + 本文档** 即可调用。

---

## 这是什么

Mesh 提供一组 **只读召回** MCP 工具。你把用户的自然语言问题交给我们，我们做：

1. **意图理解**
2. **混检召回**（极客公园周报 RAG + 硅谷 CRM）
3. 返回 **材料包**（不成文）

**最终回答由你的模型根据材料撰写。** 请不要编造材料里没有的事实。

| 你做 | Mesh 做 |
|------|---------|
| 用户对话入口、成文、展示 | 意图 + 召回材料 |

**默认召回口径与飞书里问 Mesh Bot 的周报/CRM 混检一致**（不成文、无 Hands）。  
需要时可用参数自行收窄或加宽。

---

## 你需要的凭证

向极客公园 Mesh 同学索取：

| 项 | 说明 | 示例 |
|----|------|------|
| Base URL | 服务根地址 | `https://mesh.geekpark.ai` |
| API Key | Bearer 密钥（请妥善保管，勿提交到公开仓库） | （单独发给你） |

鉴权 Header（二选一）：

```http
Authorization: Bearer <API_Key>
```

或：

```http
X-Mesh-Api-Key: <API_Key>
```

限流：默认约 **120 次/分钟/Key**（超限 `429`）。如需调高可联系对接人。

---

## 推荐用法（一句话）

**优先调用 `mesh_query`，只传用户原话 `question`。**  
不传其它参数时，按 **飞书问答同款默认** 召回；需要时再自己设 `issue_limit` / `top_k`。

---

## 工具一览

| 工具 | 何时用 | 主要参数 |
|------|--------|----------|
| **`mesh_query`** | **主入口**：用户提问 → 意图 + 材料 | `question`（必填）；可选见下表 |
| `mesh_list_issues` | 想先看最近有哪些期周报 | `limit`（默认 5，最大 8） |
| `mesh_search` | 只要关键词搜周报（一般不必） | `query`；可选 `issue_limit` / `top_k` / `slug` |
| `mesh_fetch` | 对某条 **周报** 材料要更长正文 | `id`（来自 `mesh_query` / `mesh_search`） |
| `mesh_health` | 探活 | 无 |

> CRM 材料通常没有可 `fetch` 的 `id`，请直接用返回的 `body`。

---

## `mesh_query` 参数（可自行设置）

| 参数 | 必填 | 默认 | 说明 |
|------|------|------|------|
| `question` | 是 | — | 用户原话（中英文均可） |
| `issue_limit` | 否 | **不传 = 飞书默认**（不硬锁「最近 N 期」；时间跟问句走，如「最近/本周」） | 传入则强制只看最近 N 期 Published（1～52） |
| `top_k` | 否 | **100**（与飞书成文侧预算接近） | 材料条数上限（周报+CRM），最大 200 |
| `slug` | 否 | — | 锁定某一期，如 `2026-10-13` |
| `include_crm` | 否 | `true` | 是否混入 CRM |

一般 **只传 `question`** 即可。响应里的 `scope_mode` / `params` 会标明本轮实际用的设置：

- `feishu_default`：未传 `issue_limit`
- `latest_n`：传了 `issue_limit`
- `slug`：传了 `slug`

---

## 接入方式

### 方式 A：HTTP 调 MCP（通用）

```text
POST {Base_URL}/api/v1/open/mcp
Content-Type: application/json
Authorization: Bearer <API_Key>
```

支持 JSON-RPC：`initialize` / `tools/list` / `tools/call` / `ping`。

**推荐（飞书默认）：**

```bash
curl -s https://mesh.geekpark.ai/api/v1/open/mcp \
  -H "Authorization: Bearer <API_Key>" \
  -H "Content-Type: application/json" \
  -d '{
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/call",
    "params": {
      "name": "mesh_query",
      "arguments": { "question": "公司最近发生了什么" }
    }
  }'
```

**自行加宽/收窄示例：**

```json
{
  "name": "mesh_query",
  "arguments": {
    "question": "公司最近发生了什么",
    "issue_limit": 12,
    "top_k": 150
  }
}
```

成功时，`result.content[0].text` 是材料包 JSON 字符串。

**等价 REST：**

```bash
curl -s https://mesh.geekpark.ai/api/v1/open/query \
  -H "Authorization: Bearer <API_Key>" \
  -H "Content-Type: application/json" \
  -d '{"question":"公司最近发生了什么"}'
```

探活：

```bash
curl -s https://mesh.geekpark.ai/api/v1/open/health \
  -H "Authorization: Bearer <API_Key>"
```

### 方式 B：Cursor（stdio 代理）

若已拿到本地代理（或仓库 `mesh/` 可 `import app`）：

```json
{
  "mcpServers": {
    "mesh": {
      "command": "python",
      "args": ["-m", "app.open_api.mcp_stdio"],
      "env": {
        "MESH_OPEN_API_BASE": "https://mesh.geekpark.ai",
        "MESH_OPEN_API_KEY": "<API_Key>"
      }
    }
  }
}
```

对话里让模型调 **`mesh_query`** 即可。无本地代理时用方式 A。

---

## 返回材料怎么用

| 字段 | 含义 |
|------|------|
| `materials[]` | 材料列表 |
| `materials[].source` | `weekly`（周报）或 `crm`（CRM） |
| `materials[].title` / `body` | 标题与正文 |
| `materials[].url` | 周报页链接（CRM 常为空） |
| `materials[].id` | 周报条目 id，可用 `mesh_fetch` 拉长文 |
| `scope_mode` / `params` | 本轮范围与参数 |
| `empty_hint` | 无料提示（**不是最终答案**） |
| `note` | 提醒自行成文 |

**成文约定：**

1. 只依据 `materials` 组织答案；不足可参考 `empty_hint`。  
2. 区分 `weekly` 与 `crm`。  
3. 重要对外结论请人工复核。

---

## 快速自检

1. `GET /health` + Key → `ok: true`  
2. `mesh_query` 只传 `question` → `scope_mode=feishu_default`  
3. 看到 `materials` 或 `empty_hint`  
4. 错 Key → `401`；未开通 → 联系 Mesh

---

## 常见问题

**Q：和飞书里问 Mesh 一样吗？**  
A：默认召回口径对齐（周报 + CRM）。MCP **只返材料、不成文**；飞书还有会话 / Mouth / Hands 等。

**Q：材料不够或太多怎么办？**  
A：自己传 `top_k`（最大 200）或 `issue_limit`（最大 52）覆盖默认。

**Q：能不能写飞书、发周报？**  
A：不能。本 MCP **只读召回**。

---

## 联系

接入、换 Key、调限流：联系极客公园 Mesh 对接人。
