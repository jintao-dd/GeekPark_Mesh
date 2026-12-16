# 飞书问答 × 推送 全链路扫描与下一步计划

> 扫描日期：2026-09-27（Asia/Shanghai）  
> 方法：代码入口穷尽 + 双路 explore 交叉校验  
> 锚点 commit：`10e0489` 一带；answer 默认 grok（DB）

---

## 0. 总判

**飞书 Bot 与推送/预设成文已汇合到同一大脑 `handle_message`。**  
**Web Ask 页（`/api/ask`）仍是另一条旧引擎**（`ask_turn` / `ask_engine` / `llm.answer_question`），**不在本「同线」内。**

推送产品最大缺口：

1. **正式推送未实现**（开闸仍 501）  
2. **定时 `run_due_pushes`：启动维护里跑 LLM + 写 log，不发飞书**（看起来像推了）

---

## 1. 飞书 Bot 问答全链路

### 1.1 唯一事件入口

```
飞书开放平台
  POST /api/feishu/bot/event                    main.py:1030
    raw body + headers
    handle_feishu_event                         feishu_bot.py:1051
      unwrap（encrypt 必解）
      verify_feishu_signature（无 KEY 则跳过；FEISHU_SIGNATURE_REQUIRED=1 才强制）
      ├─ url_verification / challenge → 回 challenge
      ├─ card.action.trigger(_v1) → _parse_card_action → job
      │     ⚠ 当前卡片已无 action 按钮（CardKit 2.0 改 markdown）；路径成孤儿
      │     ⚠ 此分支没有 _dedup_seen
      ├─ im.message* / message / event_callback → parse_im_message
      │     去重 _dedup_seen(message_id, TTL 15m，进程内)
      │     异步线程池 process_feishu_message_job（MESH_FEISHU_JOB_WORKERS=32）
      └─ 其它 → skipped unhandled_event
```

HTTP 映射：`bad_signature`/`bad_verification_token`→403；`decrypt_failed`→400；有 challenge→原样回。

### 1.2 Job 内路径

```
process_feishu_message_job                      feishu_bot.py:605
  bot_reply_enabled?（凭证 + FEISHU_BOT_REPLY）
    否 → 仍跑 Agent，无出站（用户体感「死了」）
    是 → CardKit 思考卡（失败 → legacy interactive）
         + stage ticker / progress 节流
         + 可选真流式（FEISHU_TRUE_STREAM=1 且 CardKit）
  envelope_from_payload → handle_message        ★大脑
  qa_log.record_answer（feishu_dm/group 默认落）
  finalize：
    CardKit 非流式 → 关流式后 **另发一条答案卡**（思考卡废弃）
    CardKit 流式   → 同一 entity 推完正文
    legacy         → patch 思考卡
  异常 → error_card(_v2)
```

### 1.3 大脑（共用）

```
handle_message                                  runtime.py:114
  resolve_identity → decide_permission → assemble_context
  session_key_of + load/save
  Supervisor / Colleague v3 → mouth(task=answer) → verify…
  enrich_answer_for_display
```

### 1.4 DM vs 群

| 点 | feishu_dm | feishu_group |
|----|-----------|--------------|
| session | `dm:{open_id}`（无后缀） | `grp:{chat_id}` |
| pending 写 | `pend:dm:{oid}` | `pend:grp:{chat_id}`（**全群共享**） |
| 队焦点 | primary_team | `feishu_chat_bindings`（**只读，无管理 UI**） |
| mentions | 少 | 解析进 payload，写确认依赖 |

### 1.5 相关但不走 Bot 事件的飞书入口

| 路径 | 作用 |
|------|------|
| `/auth/feishu` + callback | Web 登录 |
| `/auth/feishu/agent*` | Hands 个人 UAT |
| `/admin/qa` | qa_log 回看（默认 source=feishu） |
| Owner 测试推送 | 另见 §2（`send_message` 主动发） |

### 1.6 飞书侧开关

| Env | 默认 | 作用 |
|-----|------|------|
| `FEISHU_APP_ID/SECRET` | — | 出站必备 |
| `FEISHU_BOT_REPLY` | 1 | 关则无卡 |
| `FEISHU_CARDKIT` | 1 | 关则 legacy |
| `FEISHU_TRUE_STREAM` | 0 | 真流式 |
| `FEISHU_ENCRYPT_KEY` / `VERIFICATION_TOKEN` | — | 解密/验签 |
| `FEISHU_SIGNATURE_REQUIRED` | 0 | 强制签名 |
| `MESH_FEISHU_HANDS` / `_WRITE` | 0 | 读/写工具 |
| `MESH_QA_LOG` / `_EVAL` | 1 / off | 质量落库 |
| `MESH_FEISHU_JOB_WORKERS` | 32 | 并发 |

### 1.7 飞书风险清单

| 严重度 | 项 |
|--------|-----|
| 中 | 群聊共享 `pending_write` → 他人可「确认」别人的写预览 |
| 中 | `feishu_chat_bindings` 无写入 API → 群队焦点常空 |
| 中 | 多副本时进程内 dedup 失效 → 可能双答 |
| 中 | `card.action` 孤儿 + 无 dedup（若以后加回按钮） |
| 中 | planner JSON 失败 → fallback（题仍答，质量不稳） |
| 低 | `bot_reply=0` / 缺凭证 → 静默无回复 |
| 低 | 非流式 CardKit 双消息（思考卡 + 答案卡） |
| 低 | 签名默认不强制 |

---

## 2. 推送 / 预设全链路

### 2.1 成文汇合点（唯一）

```
answer_preset                                   presets.py:172
  render_question + expand_our_team_deixis（我们部门（队名））
  run_harness(channel=push, session_id=push-preset-{id}-u{uid})
    → handle_message  ★与飞书同脑
  不写 qa_log（除非 MESH_QA_LOG_EVAL=1）
```

`push` ∈ `OPEN_ID_DM_CHANNELS`；session 带 `:s…`，**不污染**私聊 `dm:{oid}`。

### 2.2 入口矩阵（一个不漏）

| # | 入口 | 成文 | 发飞书 | 落库 |
|---|------|------|--------|------|
| A | `POST /api/admin/push/send` mode=test | 是 | **是**（仅杜锦涛） | `preset_push_log` mode=test |
| B | `POST /admin/push/send-test` Form | 是 | **是** | 同上 |
| C | `POST /api/ask/presets/{id}/run` | 是 | 否 | 默认无 qa_log |
| D | 启动 `_bg_maintenance` → `run_due_pushes` | 是 | **否** | `preset_push_log` mode=schedule + `last_pushed_at` |
| E | `POST /api/admin/push/send` mode≠test | — | — | **403 或 501**（无 `send_formal_push`） |
| F | eval 脚本 harness/answer_preset | 是 | 通常否 | 可选 |

### 2.3 测试推送详图（A/B）

```
owner → send_test_push                          push_service.py:47
  lookup_test_recipient；open_id 硬闸 PUSH_TEST_OPEN_ID
  content_kind=custom → 纯文案
  else → resolve_effective_presets（个人>部门>公司，互斥层）
         串行 answer_preset 每条 → 拼「标题+答案」
         body>12k 截断
  feishu_cards.answer_card（v1 interactive，再 clip 12k）
  feishu_api.send_message
  insert_push_log
```

UI（`push_admin.html`）走 **JSON API**；Form 双轨仍存活。

### 2.4 定时 `run_due_pushes`（D）— 高危语义

- 钩在 **每次进程启动维护**（`main.py:291`），异常被 `pass` 吞掉  
- `_due_now`：daily/weekly + 时刻 ±15 分钟 + 当日未推过  
- 按 scope 扩受众（公司可很大）→ 过滤生效层 → **answer_preset 烧 LLM** → 只写 log  
- 注释自承：「飞书出站走 admin 推送页」  
- Admin 创建预设 **写死 `schedule=manual`**；但 **`POST /api/ask/presets` 可传 `schedule=daily|weekly`**（`main.py:1149-1151`）→ 不必 DB 手工也能喂到 `run_due_pushes`，启动窗口内静默烧 LLM  
- 公司预设：非 admin 经生效层可见，但 `_can_run_preset` 对 `scope=company` 返回 false（Ask `/run` 403）——以后接 UI 易踩坑

### 2.5 正式推送（E）— 设计有、代码无

设计 `PUSH_PRESET_ADMIN_DESIGN.md` 要求：`preview` + `confirm_token` + 受众 hash + 二次确认。  
代码：**无** `/api/admin/push/preview`、**无** `confirm_token`、**无** `send_formal_push`；开 `MESH_PUSH_FORMAL_ENABLED` 仍 501。

### 2.6 Admin CRUD 双轨

| 能力 | Form（legacy） | JSON（UI 主用） |
|------|----------------|-----------------|
| 页 | GET `/admin/push` | — |
| 列表/建/删/开关 | `/admin/push/presets*` | `/api/admin/push/presets*` |
| resolve / users / logs | — | 有 |
| 发测试 | `/admin/push/send-test` | `/api/admin/push/send` |
| preview / formal | — | **无** |

### 2.7 Ask 预设 API vs UI

- API：`GET/POST/DELETE /api/ask/presets*`、`POST …/run` 存在且 run 已走 Agent  
- **前端 templates/static 无任何 `/api/ask/presets` 引用** → Ask 页预设芯片未接（设计 P3）

### 2.8 推送风险清单

| 严重度 | 项 |
|--------|-----|
| **高** | 正式推未实现 |
| **高** | schedule 静默成文：耗 LLM、改 `last_pushed_at`、log 像已推、不发飞书 |
| 中 | Form/JSON 双轨 |
| 中 | 多预设串行 + 近 12k 卡 |
| 中 | 公司/部门 due 可扇出多人烧 LLM |
| 低 | push 不用 CardKit v2；默认不进 qa_log |
| 低 | push 将来若带写，`pending_key` 仍按 open_id 可能与私聊碰 |

---

## 3. 第三条脑：Web Ask（必须标清边界）

| 表面 | 入口 | 大脑 |
|------|------|------|
| 飞书私聊/群 | `/api/feishu/bot/event` | `handle_message` |
| 推送 / Ask 预设 run | `answer_preset` | `handle_message` |
| HTTP harness | `/api/agent/v1/message` | `handle_message` |
| **Ask 主聊天 UI** | **`/api/ask` + `/api/ask/stream`** | **`ask_turn` / 旧 LLM 路径** |

`app.js` 只打 `/api/ask`，**不打** Agent。  
因此：「飞书和推送同线」**成立**；「全站问答同线」**不成立**。

---

## 4. 同线对照（飞书 Bot × 推送测试）

| 阶段 | 飞书 Bot | 推送测试 |
|------|----------|----------|
| 成文 | `handle_message` | 同 |
| answer 模型 | DB `llm_task:answer` | 同 |
| 会话 | 连续 dm/grp | 隔离 push session |
| 出站 | 思考卡+终卡（常 v2） | 仅终卡 v1 |
| qa_log | 默认是 | 默认否 |
| 写 Hands | 可达（双闸） | 冷会话，通常不触 |

优化 mouth/检索/模型 → Bot+推送+预设 run **一起受益**。  
「真推到人 / 正式广播」→ 只动 `push_service` / formal / schedule。

---

## 5. 已验证 vs 未做

**已做：** 同线 harness 烟测；多模型可信榜（deepseek 7.03 / grok 6.84）；我们部门标注；卡 12k；删 dead `run_preset`；测试硬闸；tmesh/prod 默认 grok。

**未做：** 真人飞书 App 点聊；正式推；定时真发或停烧；Form 收敛；群 binding 管理；Ask UI 接预设；Web Ask 迁 Agent；全仓安全审计。

---

## 6. 下一步计划（按优先级，可直接开 PR）

### P0 — 诚实与止血（建议本周先做）

| ID | 事项 | 验收 |
|----|------|------|
| **P0-1** | **定时语义收口**：启动默认 **跳过 LLM**（或改 env `MESH_PUSH_SCHEDULE_GENERATE=0` 默认关）；管理页/log 标明「schedule=仅预生成未出站」。二选一：真接飞书（依赖 P1）或永久禁用生成。 | 重启进程不因 daily 预设烧 token；log 文案不误导 |
| **P0-2** | Form 发送改为内部转调 JSON 或 410 废弃；UI 只留一轨 | 无双入口行为差 |
| **P0-3** | 真人对照：同一 open_id、5 题，飞书私聊 vs 测试推送（intent/字数/缺口） | 对照表进 `eval/reports` |

### P1 — 正式推送产品化（要「推到人」时开）

| ID | 事项 |
|----|------|
| **P1-1** | `POST /api/admin/push/preview`：受众人数、前 20、`confirm_token`+hash |
| **P1-2** | `send_formal_push`：校验 token、无 open_id skip、小并发、全量 log；与测试硬闸严格分离 |
| **P1-3** | UI：预览 → 二次确认 → 正式按钮；`MESH_PUSH_FORMAL_ENABLED` 控制 |
| **P1-4** | （可选）定时出站复用同一闸；否则保持 P0 禁用生成 |

### P2 — 同线质量（Bot+推送一起涨）

| ID | 事项 |
|----|------|
| **P2-1** | planner JSON 解析加固 / 结构化 fallback |
| **P2-2** | 交叉名单题：口吻降级或库核（catalog 已提示 wiki≠事实） |
| **P2-3** | 可选：push 成功写入 qa_log（`source=push`）便于同表对比 |

### P3 — 飞书体验与运维债

| ID | 事项 |
|----|------|
| **P3-1** | 群 `feishu_chat_bindings` 管理 API/页 |
| **P3-2** | 群 pending 按操作者隔离（或确认必须 @发起人） |
| **P3-3** | 清理或复活 `card.action`（加回则补 dedup） |
| **P3-4** | 多副本 dedup（Redis/DB）若上多实例 |
| **P3-5** | 文档：标 `ARCHITECTURE_HANDOVER` 过时；以本文 + `FEISHU_AGENT_V1` 为准 |

### P4 — 更大产品决策（单独立项，勿混进推送 PR）

| ID | 事项 |
|----|------|
| **P4-1** | Web Ask（`/api/ask`）是否迁到 `handle_message` |
| **P4-2** | Ask 页接上 `/api/ask/presets` 芯片 |
| **P4-3** | Hands 写路径 / 全仓安全审计 |

---

## 7. 建议执行切片

| 日序 | 做 | 不做 |
|------|----|------|
| **D1** | P0-1 + P0-2；commit → ship tmesh → 冒烟 | 不开 formal；不碰 Web Ask 迁移动 |
| **D2** | P0-3 真人 5 题对照 | — |
| **D3+** | 产品确认要正式推 → 冻结 P1 设计后实现 | 未确认前不写 formal |

**默认下一刀（若你只说「继续做」）：P0-1 定时止血 + P0-2 双轨收敛。**

---

## 8. 核心文件索引

- Bot：`feishu_bot.py` / `feishu_api.py` / `feishu_cards.py` / `feishu_reply.py`  
- 大脑：`runtime.py` / `harness.py` / `session_state.py` / `identity.py` / `permission.py`  
- 推送：`presets.py` / `push_service.py` / `main.py` admin+ask presets 段  
- 质量：`qa_log.py` / `/admin/qa`  
- 设计：`PUSH_PRESET_ADMIN_DESIGN.md`（P1 对照）  
- Web Ask（非同线）：`main._run_ask` / `ask_turn` / `static/app.js`

---

*本扫描只出地图与计划，未改业务代码。*
