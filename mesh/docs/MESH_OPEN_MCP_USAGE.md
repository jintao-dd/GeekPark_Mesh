# Mesh 开放召回 MCP · 使用指南

> **发给合作方的文档。** 更新：2026-10-15  
> 你只需要：**Base URL + API Key + 本文**。

---

## 一句话

把用户的问题交给工具 **`mesh_query`**。  
Mesh 做意图理解 + 混检召回（周报 RAG + CRM），返回 **材料包**；**最终回答由你的模型根据材料撰写**，不要编造。

默认召回口径与飞书里问 Mesh Bot 的周报/CRM 一致（不成文、无 Hands）。  
需要时可用参数自行加宽或收窄。

---

## 1. 凭证

向极客公园 Mesh 对接人索取：

| 项 | 说明 |
|----|------|
| Base URL | 生产：`https://mesh.geekpark.ai`（测试环境另告知） |
| API Key | 一串 Bearer 密钥，勿提交到公开仓库（对接人侧会登记 label + 备注，标明是谁的 Key） |

鉴权（二选一）：

```http
Authorization: Bearer <API_Key>
```

```http
X-Mesh-Api-Key: <API_Key>
```

| 现象 | 含义 |
|------|------|
| `401` | Key 错误或缺失 |
| `429` | 超限（默认约 **120 次/分钟/Key**） |
| `503` | 服务端未开通 Open API |

---

## 2. 工具

| 工具 | 用途 |
|------|------|
| **`mesh_query`** | **主入口**：自然语言 → 意图 + 周报/CRM 材料 |
| `mesh_list_issues` | 列出最近已发布周报期次 |
| `mesh_search` | 底层关键词搜周报（一般不必用） |
| `mesh_fetch` | 按周报材料的 `id` 取更长正文 |
| `mesh_health` | 探活 |

> CRM 材料通常没有可 `fetch` 的 `id`，直接用返回的 `body`。

---

## 3. `mesh_query` 参数

| 参数 | 必填 | 默认 | 说明 |
|------|------|------|------|
| `question` | **是** | — | 用户原话（中/英） |
| `issue_limit` | 否 | **不传 = 飞书默认** | 不传：不硬锁「最近 N 期」，时间跟问句走（如「最近/本周」）。传入：只看最近 N 期 Published（1～52） |
| `top_k` | 否 | **100** | 材料条数上限（周报+CRM），最大 **200** |
| `slug` | 否 | — | 锁定单期，如 `2026-10-13` |
| `include_crm` | 否 | `true` | 是否混入 CRM |

**推荐：只传 `question`。**

响应里可看本轮实际设置：

| `scope_mode` | 含义 |
|--------------|------|
| `feishu_default` | 未传 `issue_limit`（飞书默认） |
| `latest_n` | 传了 `issue_limit` |
| `slug` | 传了 `slug` |

---

## 4. 怎么接

### 4.1 HTTP 调 MCP（通用）

```text
POST {Base_URL}/api/v1/open/mcp
Content-Type: application/json
Authorization: Bearer <API_Key>
```

协议方法：`initialize` / `tools/list` / `tools/call` / `ping`。

**推荐调用：**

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

成功时：`result.content[0].text` 是材料包 JSON 字符串，解析后按 `materials` 成文。

**自行覆盖默认：**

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

### 4.2 等价 REST（不走 MCP 协议时）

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

### 4.3 Cursor（stdio 代理）

若已提供本地代理（或可 `import app` 的 `mesh/` 环境）：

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

对话中让模型调用 **`mesh_query`**。没有代理时用 §4.1 即可。

---

## 5. 材料怎么用

| 字段 | 含义 |
|------|------|
| `materials[]` | 材料列表 |
| `materials[].source` | `weekly`（周报）或 `crm`（CRM） |
| `materials[].title` / `body` | 标题与正文 |
| `materials[].url` | 周报页链接（CRM 常为空） |
| `materials[].id` | 周报 id，可 `mesh_fetch` |
| `scope_mode` / `params` | 本轮范围与参数 |
| `empty_hint` | 无料提示（**不是最终答案**） |
| `sources` | 周报 / CRM 条数汇总 |

**成文约定**

1. 只依据 `materials`；不足时说明材料不足，可参考 `empty_hint`。  
2. 区分周报与 CRM，勿把 CRM 写成「已上线周报」。  
3. 重要对外结论请人工复核；本接口不代表官方口径。

---

## 6. 自检

1. `GET /api/v1/open/health` → `ok: true`  
2. `mesh_query` 只传 `question` → `scope_mode` 为 `feishu_default`  
3. 有 `materials` 或非空 `empty_hint`  

---

## 7. FAQ

**和飞书里问 Mesh 一样吗？**  
默认召回对齐（周报 + CRM）。MCP **只返材料、不成文**；飞书还有会话、成文、Hands 等。

**材料不够 / 太多？**  
传 `top_k`（≤200）或 `issue_limit`（≤52）覆盖默认。

**能写飞书、发周报吗？**  
不能。本 MCP **只读召回**。

**Key 丢了？**  
联系对接人作废并换发。

---

接入 / 换 Key / 调限流：联系极客公园 Mesh 对接人。
