# 全员飞书推送 · 预设问题后台设计

> **对应快照：** `VERSION_SNAPSHOT_2026-09-27.md`  
> **权限标杆：** 与 EDM 同级 → **仅 owner**（`auth.require(..., "owner")` + `perms.edm`）  
> **安全底线：** 测试推送只能发给 **杜锦涛**（`ou_fd65363b8ed1e5ddb93dd56e86a35b9b`）；任何测试路径不得可配置改成他人。

---

## 1. 目标

Owner 在一个后台页完成三件事：

1. **配置预设问题**（个人 / 部门 / 公司默认）  
2. **理解每人实际生效哪套题**（个人 > 部门 > 默认）  
3. **主动推飞书消息**（先测后正；正式推有二次确认与受众预览）

不在本页做：改 Agent 模型、改周报、改 EDM 名单。

---

## 2. 信息架构

### 2.1 入口

- 路径建议：`/admin/push`（导航文案：**推送**）  
- 挂在 `adm_top.html`，紧挨 **EDM**，同一 `{% if perms.edm %}` 可见  
- 后端所有写/推接口：`auth.require(request, "owner")`（与 `/admin/edm` 一致）

### 2.2 页面三块（一屏可扫）

对齐 `edm_admin.html` 的节奏：顶栏说明 → 设置区 → 主表 → 操作日志。

```
┌─────────────────────────────────────────────────────────┐
│ 推送 · GeekPark Mesh                                    │
│ 预设问题按「个人 > 部门 > 公司默认」生效；飞书主动推送。 │
│ ⚠ 测试推送固定发给杜锦涛，无法改收件人。                 │
├─────────────────────────────────────────────────────────┤
│ A. 公司默认预设（scope=company）                         │
│    [标题] [问题模板…] [启用] [保存]                      │
├─────────────────────────────────────────────────────────┤
│ B. 部门预设（scope=team）                                │
│    队选择器 | 预设列表 | 新增/编辑/停用                  │
├─────────────────────────────────────────────────────────┤
│ C. 个人预设（scope=user）                                │
│    搜人（display / username / open_id）| 预设列表         │
├─────────────────────────────────────────────────────────┤
│ D. 推送面板                                              │
│    受众：○ 测试（杜锦涛） ○ 按部门 ○ 全员 ○ 勾选名单     │
│    内容：○ 每人生效预设问答结果  ○ 自定义通知文案        │
│    [预览受众 N 人] [测试推送] [正式推送·二次确认]         │
├─────────────────────────────────────────────────────────┤
│ E. 推送记录（preset_push_log + 扩展字段）                │
└─────────────────────────────────────────────────────────┘
```

视觉：复用 EDM 的白底表格、绿成功/红警告条、`MeshDialog.confirm`；不做第二套设计系统。

---

## 3. 预设生效规则（核心）

### 3.1 优先级（对「某一个用户」）

对用户 U（有 `user_id`、`team`）：

1. 若存在 **启用中** 的 `scope='user' AND user_id=U.id` 预设集合 → **只用这批**（个人完全覆盖）  
2. 否则若存在 **启用中** 的 `scope='team' AND target_team=U.team` → **只用部门这批**  
3. 否则使用 **启用中** 的 `scope='company'` → **公司默认**  
4. 若仍为空 → **不推问答内容**（可推「自定义通知」；Ask 页无题可显示产品内置空态，不在此页硬编码热门问法）

> **注意：** 今日 `presets.list_for_user` 是三层**并集**，与本规则冲突。实现时新增 `resolve_effective_presets(con, user) -> list[dict]`，Ask 列表 API 与推送共用；旧并集行为废弃或仅 admin 调试可见。

### 3.2 多条预设

同一层允许多条（例如部门 3 道题）。推送时按 `id` 升序逐条问答，或合并成一条飞书卡片分节（见 §5）。  
「个人有 1 条」即视为该层生效，**不再混入部门/公司题**（避免一个人收到两套互相打架的题）。

### 3.3 模板变量（沿用现有）

`{team}` / `{user}` / `{today}` → `presets.render_question`。

### 3.4 与现有表的映射

| UI | DB `scope` | 关键字段 |
|---|---|---|
| 个人 | `user` | `user_id` |
| 部门 | `team` | `target_team`（Mesh 业务队名，与 `users.team` 一致） |
| 公司默认 | `company` | `user_id`/`target_team` 为空 |

调度字段可先保留 `schedule=manual|daily|weekly`；**本页一期只做手动推**，定时推等飞书链路稳定后再开（仍走 `run_due_pushes`，但必须接同一安全闸与 `resolve_effective`）。

---

## 4. 权限与安全闸（不可妥协）

### 4.1 ACL

| 动作 | 角色 |
|---|---|
| 打开页面 / CRUD 任意层预设 | owner |
| 预览受众 | owner |
| 测试推送 | owner |
| 正式推送 | owner |
| viewer/editor/admin | **403**（与 EDM 一致；admin 也不能发） |

`perms` 增加 `"push": is_owner`（或直接复用 `"edm"` 开关挂导航，后端仍 require owner）。

### 4.2 测试推送硬闸

常量（代码内，不放表单）：

```text
PUSH_TEST_OPEN_ID = "ou_fd65363b8ed1e5ddb93dd56e86a35b9b"  # 杜锦涛
PUSH_TEST_DISPLAY = "杜锦涛"
```

规则：

1. 请求 `mode=test` 时，**忽略** body 里任何 `user_ids` / `open_ids` / `team` / `to`。  
2. 解析收件人 = 仅杜锦涛一人（按 `users.feishu_open_id` 或花名册兜底）。  
3. 若库中找不到该 open_id → **拒绝发送**并提示绑定，绝不 fallback 到「随便一个人」。  
4. UI：「测试推送」按钮旁写死文案「仅发给杜锦涛」；无收件人输入框。  
5. 自动化测试断言：mock `send_message` 时 `receive_id` 必须等于上述 open_id。

### 4.3 正式推送闸

1. 必须 `mode=formal` + `confirm_token`（服务端签发的短时 token，预览受众时下发）。  
2. 前端 `MeshDialog.confirm`：展示「将向 N 人推送；前 20 人名单」。  
3. 服务端再次计算受众集合，与 token 内 hash 不一致则拒绝（防预览后改参数）。  
4. 无 `feishu_open_id` 的用户：**跳过并记 log**，不阻断整批；摘要里报告 skip 数。  
5. 默认 UI 不选「全员」；打开「全员」需再勾「我确认影响范围」。  
6. 环境开关（建议）：`MESH_PUSH_FORMAL_ENABLED` 默认 tmesh=`0`、prod 由 owner 显式开；未开时正式按钮 disabled。

### 4.4 防误伤清单

- 测试路径零可配置收件人  
- 正式路径双确认 + 受众 hash  
- 所有推送写 `preset_push_log`（扩字段见 §6）  
- 限流：同一 owner 正式推全员冷却（如 10 分钟）  
- 不在 Ask 的 viewer API 暴露「代他人推送」

---

## 5. 推送内容形态

### 5.1 模式 A · 预设问答结果（主路径）

对每个收件人 U：

1. `presets = resolve_effective_presets(U)`  
2. 若空 → 跳过或发「尚未配置预设」短提示（产品可选；默认跳过）  
3. 对每条 preset：`render_question` → 走与飞书一致的 harness/ask 只读路径（**Published only**，权限按 U 的 team/role）  
4. 组装飞书 **interactive 卡片**：标题「Mesh 提醒」、每题一节（问 + 答摘要）、链到 tmesh/prod Ask（可选）

注意：推送是 **代表用户视角** 跑问答，不是 owner 视角；跨团队可见性跟 U 一致。

### 5.2 模式 B · 自定义通知（辅）

纯文案 + 可选链接；不跑 LLM。用于「本周周报已上线」类广播。  
仍受同一测试/正式闸约束。

### 5.3 卡片长度

单用户多题时：答案截断到卡片安全长度（如合计 ≤ 4000 字），全文可写「在 Mesh 查看」；完整答写入 log 或会话表可选。

---

## 6. API 草案（均 owner）

| Method | Path | 说明 |
|---|---|---|
| GET | `/admin/push` | HTML 页 |
| GET | `/api/admin/push/presets?scope=&team=&user_id=` | 列表 |
| POST | `/api/admin/push/presets` | 创建 |
| PATCH | `/api/admin/push/presets/{id}` | 更新/启用停用 |
| DELETE | `/api/admin/push/presets/{id}` | 删除 |
| GET | `/api/admin/push/resolve?user_id=` | 预览某人生效预设（调试用） |
| POST | `/api/admin/push/preview` | 算受众 + 返回 `confirm_token` + 前 20 人 |
| POST | `/api/admin/push/send` | `mode=test\|formal`；test 强制杜锦涛 |
| GET | `/api/admin/push/logs?limit=` | 最近记录 |

`preview` / `send` body 示例：

```json
{
  "mode": "test",
  "content_kind": "effective_presets",
  "audience": { "kind": "test" },
  "confirm_token": null,
  "custom_text": null
}
```

正式：

```json
{
  "mode": "formal",
  "content_kind": "effective_presets",
  "audience": { "kind": "team", "team": "编辑部" },
  "confirm_token": "…",
  "custom_text": null
}
```

`audience.kind`：`test` | `team` | `company` | `users`（`user_ids:[]`）。

---

## 7. 数据扩展（最小）

现有表够用一期；建议增量：

**`preset_push_log` 增加（可 JSON 列或新列）：**

- `mode`：`test` / `formal`  
- `feishu_open_id`  
- `receive_display`  
- `message_id`（飞书返回）  
- `audience_kind`  
- `content_kind`  
- `preset_ids`（逗号或 JSON）  
- `operator_user_id`（谁点的发送）

迁移：`schema` bump 小版本即可；SQLite/PG 双写路径跟现有 `db.py` 惯例。

**可选新表 `push_campaigns`：** 一次正式推的汇总（N 成功/失败/跳过）。一期可用 log 聚合代替。

---

## 8. 实现要点（工程）

1. **`resolve_effective_presets`** 单测：个人盖部门、部门盖公司、全空。  
2. **`send` test 单测**：无论 audience 怎么传，mock 只收到杜锦涛。  
3. **复用** `feishu_api.send_message`；卡片 builder 可抽自 `feishu_bot` 的 interactive 结构，避免复制粘贴大段。  
4. **问答执行**：优先 `ask_engine` / harness 只读路径；超时与失败写入 log，不重试轰炸飞书。  
5. **并发**：正式全员用队列或小并发（如 3），避免打爆 LLM；进度可简单轮询 logs。  
6. **禁止**在 Ask 的 `/api/ask/presets` 上给 viewer 加「推给别人」。  
7. **禁止**正则特判某人问法当默认题（遵守 mesh-no-regex-intent）；默认题走 `scope=company` 配置。

---

## 9. UI 文案与交互细节

- 页头警告条（红底）：「测试推送固定发给杜锦涛，不会发给其他人。」  
- 「预览受众」主按钮；「测试推送」次按钮；「正式推送」主色但默认 disabled，直到 preview 成功且（若全员）勾选确认。  
- 部门表：一行一个 team + 预设条数 + 启用状态。  
- 个人表：搜索后展示「当前生效来源：个人 / 部门(编辑部) / 公司默认 / 无」。  
- 编辑预设用侧滑或页内表单即可，不必上 SPA。

---

## 10. 验收清单（tmesh）

1. owner 能开页；非 owner 403。  
2. 为杜锦涛配个人题 → resolve 显示个人；删个人后落到其部门；再删部门落到公司默认。  
3. 点「测试推送」→ 仅杜锦涛飞书收到卡片；log `mode=test`。  
4. 尝试在 API 里塞其他 open_id → 仍只发杜锦涛（或 400）。  
5. `MESH_PUSH_FORMAL_ENABLED=0` 时正式推 403/disabled。  
6. 正式推（小范围部门）二次确认后，受众人数与 preview 一致；无 open_id 用户 skip。  
7. 不触发 Preview/Publish/全量 Ask 以外的写路径。

---

## 11. 分期

| 期 | 范围 |
|---|---|
| **P0（先做）** | 页 + CRUD 三层预设 + `resolve_effective` + **仅测试推杜锦涛** + log |
| **P1** | 正式推部门 / 勾选人 + confirm_token + formal 开关 |
| **P2** | 全员正式 + 冷却 + campaign 汇总；定时 `run_due_pushes` 接飞书且共用闸 |
| **P3** | Ask 前端展示生效预设 chips（只读个人视角） |

---

## 12. 明确不做

- 测试模式可编辑收件人  
- admin（非 owner）发推送  
- 推送用 owner 权限查别人不可见的团队隐私数据  
- 为「助听器/具身/面壁」等热词写默认题特判  
- 用 `docker cp` 热修当发布  

---

*设计对齐现有 EDM 页与 `presets.py`；落地时以本文件 + 版本快照为验收契约。*
