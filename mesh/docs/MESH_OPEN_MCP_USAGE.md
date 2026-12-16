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

向 **@杜锦涛 / @张山山** 索取 API Key（内部在后台「开放 API」页开具）。

| 项 | 说明 |
|----|------|
| Base URL | 生产：`https://mesh.geekpark.ai`（测试环境另告知） |
| API Key | 一串 Bearer 密钥；对接人侧会登记 label + 备注 |

鉴权二选一（请求头）：

```http
Authorization: Bearer <API_Key>
```

```http
X-Mesh-Api-Key: <API_Key>
```

| HTTP | 含义 |
|------|------|
| `401` | Key 错误或缺失 |
| `429` | 超限（默认约 **120 次/分钟/Key**） |
| `503` | 服务端未开通 Open API |

**密钥保管**

- Key 请各自保管，不要写进公开仓库或群公告正文。  
- 用环境变量 / 私密配置存放；丢失请联系换发。  
- 传输已是 **HTTPS（TLS）**，Key 放请求头即可，**不必再对请求体做业务层加密**。

---

## 2. 工具一览

| 工具 | 用途 |
|------|------|
| **`mesh_query`** | **主入口**：自然语言 → 意图 + 周报/CRM 材料 |
| `mesh_list_issues` | 列出最近已发布周报期次 |
| `mesh_search` | 底层关键词搜周报（一般不必用） |
| `mesh_fetch` | 按周报材料的 `id` 取更长正文 |
| `mesh_health` | 探活 |

说明：

- CRM 材料通常没有可 `fetch` 的 `id`，直接用返回的 `body`。  
- `mesh_query` 在 MCP 下返回的 `result.content[0].text` 是 **JSON 字符串**，需先 `JSON.parse` 再读 `materials`。

---

## 3. `mesh_query` 参数

| 参数 | 必填 | 默认 | 说明 |
|------|------|------|------|
| `question` | **是** | — | 用户原话（中/英） |
| `issue_limit` | 否 | **不传 = 飞书默认** | 不传：不硬锁「最近 N 期」，时间跟问句走。传入：只看最近 N 期 Published（1～52） |
| `top_k` | 否 | **100** | 材料条数上限（周报+CRM），最大 **200** |
| `slug` | 否 | — | 锁定单期，如 `2026-10-13` |
| `include_crm` | 否 | `true` | 是否混入硅谷 CRM；只要周报可传 `false` |

**推荐：只传 `question`。**

响应里可核对本轮实际设置：

| `scope_mode` | 含义 |
|--------------|------|
| `feishu_default` | 未传 `issue_limit`（飞书默认） |
| `latest_n` | 传了 `issue_limit` |
| `slug` | 传了 `slug` |

`materials[]` 单条常见字段：`title`、`section`、`body`、`source`（`weekly` / `crm`）、`source_tier`、`issue_label`、`url`、`id`（周报可能有）、`kind`（CRM 如 `take` / `interaction`）。

**体量与超时（接入注意）**

- 默认 `top_k=100` 时材料包可能较大，会占用**你方模型**的上下文 token；不够再加大，过大可先降 `top_k`。  
- 召回（尤其含 CRM）可能需 **数秒**，客户端超时建议 ≥ **30s**，勿用 3～5s 短超时。

---

## 4. 怎么接

### 4.1 HTTP 调 MCP（通用，推荐）

```text
POST https://mesh.geekpark.ai/api/v1/open/mcp
Content-Type: application/json
Authorization: Bearer <API_Key>
```

协议方法：`initialize` / `tools/list` / `tools/call` / `ping`。

推荐调用：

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

成功时：`result.content[0].text` → 解析为材料包 JSON → 按 `materials` 成文。

需要覆盖默认时：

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
# 查询（与 mesh_query 同口径）
curl -s https://mesh.geekpark.ai/api/v1/open/query \
  -H "Authorization: Bearer <API_Key>" \
  -H "Content-Type: application/json" \
  -d '{"question":"公司最近发生了什么"}'

# 探活
curl -s https://mesh.geekpark.ai/api/v1/open/health \
  -H "Authorization: Bearer <API_Key>"
```

### 4.3 Cursor（远程 HTTP，最简单）

写入用户级 `~/.cursor/mcp.json`（Windows：`C:\Users\<你>\.cursor\mcp.json`）：

```json
{
  "mcpServers": {
    "geekpark-mesh": {
      "type": "streamable-http",
      "url": "https://mesh.geekpark.ai/api/v1/open/mcp",
      "headers": {
        "Authorization": "Bearer <API_Key>"
      }
    }
  }
}
```

保存后重载 MCP / 重启 Cursor。对话里让模型调用 `mesh_query` 即可。

### 4.4 Cursor（本地 stdio 代理，可选）

若已有可 `import app` 的 `mesh/` 环境：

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

### 4.5 Claude Code

```bash
claude mcp add geekpark-mesh \
  --transport http \
  --url https://mesh.geekpark.ai/api/v1/open/mcp \
  --header "Authorization: Bearer <API_Key>"
```

或写入 `~/.claude.json` / 项目 `.mcp.json`：

```json
{
  "mcpServers": {
    "geekpark-mesh": {
      "type": "http",
      "url": "https://mesh.geekpark.ai/api/v1/open/mcp",
      "headers": {
        "Authorization": "Bearer <API_Key>"
      }
    }
  }
}
```

Claude Code 建议写明 `type: "http"`（不要只写 `url` 不写 `type`）。

### 4.6 Codex（OpenAI）

`~/.codex/config.toml`：

```toml
[mcp_servers.geekpark-mesh]
url = "https://mesh.geekpark.ai/api/v1/open/mcp"
bearer_token_env_var = "MESH_MCP_TOKEN"
```

先设置环境变量 `MESH_MCP_TOKEN=<API_Key>`，再 `codex mcp list` 确认。

---

## 5. 材料怎么用

| 字段 | 含义 |
|------|------|
| `materials[]` | 材料列表 |
| `materials[].source` | `weekly`（周报）或 `crm`（CRM） |
| `materials[].title` / `body` | 标题与正文 |
| `materials[].url` | 周报页链接（CRM 常为空） |
| `materials[].id` | 周报 id，可 `mesh_fetch` |
| `materials[].kind` | CRM 子类型（如 `take` / `interaction`） |
| `scope_mode` / `params` | 本轮范围与参数 |
| `empty_hint` | 无料提示（**不是最终答案**） |
| `sources` | 周报 / CRM 条数汇总 |

**成文约定**

1. 只依据 `materials`；不足时说明材料不足，可参考 `empty_hint`。  
2. 区分周报与 CRM，勿把 CRM 写成「已上线周报」。  
3. 重要对外结论请人工复核；本接口不代表官方口径。  
4. 不要编造材料里没有的人名、数字、结论。

---

## 6. 自检清单

1. `GET /api/v1/open/health` → `ok: true`  
2. `mesh_query` 只传 `question` → `scope_mode` 为 `feishu_default`  
3. 有 `materials`，或非空 `empty_hint`  
4. （客户端）能列出工具：`mesh_query` / `mesh_list_issues` / `mesh_search` / `mesh_fetch` / `mesh_health`

---

## 7. FAQ

**和飞书里问 Mesh 一样吗？**  
默认召回对齐（周报 + CRM）。MCP / Open API **只返材料、不成文**；飞书还有会话、成文、Hands 等。

**材料不够 / 太多？**  
传 `top_k`（≤200）或 `issue_limit`（≤52）覆盖默认；或加 `slug` 锁一期。材料太多时优先降 `top_k`，减轻你方上下文占用。

**只要周报、不要 CRM？**  
`include_crm: false`。

**能写飞书、发周报吗？**  
不能。本 MCP **只读召回**。

**要不要额外加密？**  
不必。生产入口已是 HTTPS；做好 Key 保管与换发即可。

**超时怎么设？**  
建议客户端 ≥ 30s；召回含 CRM 时偶发更慢。

**Cursor / Claude / Codex 都能用吗？**  
能。同一 Base URL + Key；各客户端配置见 §4.3–4.6。

**Key 丢了 / 换 Key / 调限流？**  
联系 @杜锦涛 / @张山山 作废并换发；限流默认约 120 次/分钟/Key。

---

接入 / 换 Key / 调限流：联系 @杜锦涛 / @张山山。
