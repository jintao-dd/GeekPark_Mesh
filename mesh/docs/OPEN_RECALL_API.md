# Mesh 对外只读召回 · API / MCP（对内）

> 更新：2026-10-15 · 线上镜像含 `92170fa` 及之后  
> **发给合作方请用：** [`MESH_OPEN_MCP_USAGE.md`](./MESH_OPEN_MCP_USAGE.md)  
> 本文：运维开关、协议细节、与飞书差异、代码位置。

---

## 0. 文档分工

| 文档 | 读者 |
|------|------|
| [`MESH_OPEN_MCP_USAGE.md`](./MESH_OPEN_MCP_USAGE.md) | 外部接入方 |
| 本文 | Mesh 内部（开 Key、联调、改代码） |

---

## 1. 当前状态（运维）

| 项 | 状态 |
|----|------|
| 代码 / 路由 | 已上线 tmesh / prod：`/api/v1/open/*` |
| 开关 | **无可用 Key（env 空且 DB 无启用）→ `503`** |
| 开 Key（推荐） | 后台 **`/admin/open`**（owner）：新建 / 停用 / 看各 label 调用量 |
| 开 Key（兼容） | `.env` 的 `MESH_OPEN_API_KEYS` → recreate `mesh` + `mesh-worker` |
| 入口 | prod `https://mesh.geekpark.ai` · tmesh `https://tmesh.geekpark.net` |

```bash
# 有 key 后
curl -s https://mesh.geekpark.ai/api/v1/open/health \
  -H "Authorization: Bearer <key>"
# → ok / principal / mode=recall_only
```

后台页：`/admin/open`（账号需 owner）— Key 明文仅创建时展示一次；用量来自 `agent_qa_log` source=open。

兼容 env 示例（`secret:label|备注`）：

```text
MESH_OPEN_API_KEYS=随机长secret:mesh-try|杜锦涛自测,另一把:partner-acme|某某公司对接
MESH_BASE_URL=https://mesh.geekpark.ai
# 可选：MESH_OPEN_API_RATE_PER_MIN=120
# 全量响应 JSONL：data/logs/open_api/YYYY-MM-DD.jsonl（MESH_OPEN_API_FULL_LOG=0 可关）
```

---

## 2. 产品定位

```
对方 AI 里用户提问
  → REST / MCP
  → Mesh：意图（ask_engine.prepare）+ 混检（周报 + CRM）
  → materials[]（不成文）
  → 对方模型成文
```

**不做：** Mouth、飞书写入、Publish、Hands、官方口径代答。  
**勿与** 内部「飞书 Hands MCP」混淆。

| 源 | 默认 |
|----|------|
| 周报 hybrid（Published） | 开 |
| CRM（`crm.search`） | 开；库空则 `crm_meta.skipped` |
| Hands / Mouth | 无 |

材料预算约 **周报 2/3 + CRM 1/3**，总数 ≤ `top_k`。

---

## 3. 鉴权与限流

- Header：`Authorization: Bearer …` 或 `X-Mesh-Api-Key: …`
- 错/缺 Key → `401`；未配置任何 Key → `503`
- Open 限流桶：`open:<key_id>`，默认 **120/分钟**（`MESH_OPEN_API_RATE_PER_MIN`）
- 与站内 Ask 的 `MESH_ASK_RATE_PER_MIN`（默认 40）**分开**

---

## 4. 主入口

### REST

`POST /api/v1/open/query`

| 字段 | 说明 |
|------|------|
| `question` / `q` / `query` | 必填 |
| `issue_limit` | 可选；不传 = **飞书默认**（不硬锁最近 N 期）；传则最近 N 期（1～52） |
| `top_k` | 可选；默认 **100**，最大 **200** |
| `slug` | 可选，锁单期 |
| `include_crm` | 默认 `true` |

响应要点：`mode=intent_mixed_recall`，`scope_mode`，`params`，`materials[]`，`sources`，`empty_hint`。

`scope_mode`：`feishu_default` | `latest_n` | `slug`。

### MCP

`POST /api/v1/open/mcp` · JSON-RPC：`initialize` / `tools/list` / `tools/call` / `ping`

主工具 **`mesh_query`**（参数同上）。  
`result.content[0].text` = 材料包 JSON 字符串。

其它工具：`mesh_health` / `mesh_list_issues` / `mesh_search` / `mesh_fetch`。

Server：`mesh-open-recall` · protocol `2024-11-05` · version `1.1.0`。

---

## 5. 全量路由

| 方法 | 路径 | 用途 |
|------|------|------|
| GET | `/api/v1/open/health` | 探活 |
| GET | `/api/v1/open/issues` | 最近期次 |
| POST | `/api/v1/open/query` | 主入口 |
| POST | `/api/v1/open/search` | 关键词（仅周报） |
| POST/GET | `/api/v1/open/fetch` | 周报按 id |
| POST | `/api/v1/open/mcp` | MCP |
| GET | `/api/v1/open/mcp/tools` | 工具清单 |

---

## 6. 材料字段

| 字段 | weekly | crm |
|------|--------|-----|
| `source` | `weekly` | `crm` |
| `id` | 可 `fetch` | 常空 |
| `title` / `section` / `body` | 有 | 有 |
| `url` | 有 | 常空 |
| `kind` | — | CRM 子类型 |

---

## 7. 与飞书 Bot

| | 飞书问答 | Open API / MCP |
|--|----------|----------------|
| 入口 | 飞书 | 对方 AI |
| 召回默认 | prepare + CRM | **同系默认**（可 `issue_limit`/`top_k` 覆盖） |
| Hands | 可能有 | 无 |
| 成文 | Mouth | **对方** |
| 身份 | 飞书用户 / 灰度名单 | API Key |

---

## 8. 发给合作方最小包

1. Base URL  
2. API Key（`secret:label`）  
3. **`MESH_OPEN_MCP_USAGE.md`**  
4. 建议自检：`health` → `mesh_query` 一问  

---

## 9. 代码

| 路径 | 说明 |
|------|------|
| `app/open_api/recall.py` | query / search / fetch |
| `app/open_api/router.py` | HTTP |
| `app/open_api/mcp_protocol.py` | MCP |
| `app/open_api/mcp_stdio.py` | Cursor 代理 |
| `app/open_api/keys.py` | Key |
| `app/ask_rate.py` | Open 120/min |
| `tests/test_open_api_recall.py` | 契约 |

---

## 10. 监控落库（P0）

**质量台（摘要）** — `POST /query` / MCP `mesh_query` → `agent_qa_log`：

- `source=open` · `channel=open_api|open_mcp`
- 存：question、**key label + 备注**、n/sources/scope_mode、latency、标题摘要  
- **不存**整包 `materials` body  
- 回看：`/admin/qa?source=open`（提问人处显示 `label（备注）`）

**全量日志（完整返回）** — JSONL 文件：

- 路径：`data/logs/open_api/YYYY-MM-DD.jsonl`（容器内 `/srv/mesh/data/logs/open_api/`）
- 每行一条：question、principal/note、完整 `result`（含 materials）
- 开关：`MESH_OPEN_API_FULL_LOG`（默认开）

## 11. 冒烟

1. 配 `MESH_OPEN_API_KEYS`，recreate web+worker  
2. health → ok；错 key → 401；未配 → 503  
3. query 不传 `issue_limit` → `scope_mode=feishu_default`，`params.top_k=100`  
4. 传 `issue_limit=2` → `scope_mode=latest_n`  
5. `tools/list` 含 `mesh_query`  
6. `/admin/qa?source=open` 能看到刚打的问句  
7. `pytest tests/test_open_api_recall.py tests/test_qa_log.py -q`
