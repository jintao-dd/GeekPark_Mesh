# Mesh 版本快照 · 2026-09-27

> **用途：** 定稿「当前这一版」的能力、评测结论与已知缺口，方便做完「全员飞书推送 / 预设问题」后台后按同一基线继续完善。  
> **读者：** 产品 + 工程  
> **原则：** 只写已验证事实；推荐项单独标注「启发式」或「库内核对」。

---

## 0. 一句话结论

当前主干已具备：**Colleague Agent（飞书问答）+ mouth 截断修复 + raw_snippet 优先成文 + 后台可配模型清单对比基线**。  
**catalog v2**（5 模型 × 19 题 = 95）在 tmesh 跑完：wiki 文风首选 **grok-4.1-fast**；交叉名单类题事实更靠 **qwen3.5-plus** 一侧（库内核对，不是 wiki 分）。  
**全员推送后台尚未实现**；底层已有 `user_ask_presets` / `preset_push_log` / 定时钩子，但飞书出站未接、生效优先级未按「个人 > 部门 > 默认」收敛。

---

## 1. 代码与环境锚点

| 项 | 值 |
|---|---|
| 本地 HEAD（本快照时） | `4d4dffd` · `2026-09-26 22:56 +0800` · `chore(eval): exclude claude models…` |
| 分支 | `feat/relation-pipeline-v2-embedding`（相对 origin ahead 若干；含未提交 eval 产物） |
| 关键近期已合入 | `4660316` mouth 默认 token 抬高；`8772c1c` claim 误拒；`ef46fe3` raw_snippet；`31c4c1c` slug/超链接/CRM 别名 |
| tmesh 入口 | https://tmesh.geekpark.net |
| prod 入口 | https://mesh.geekpark.ai |
| tmesh `/healthz`（抽检） | `REPRO_STATUS=PASS`；`agent_v1=true`；`schema_version=1.9.0`；vector OFF；chunk_index≈726 |
| 本地 `ENV_REPRO_BASELINE.tmesh.json` | **过期**（仍记 `ddb9834` / 2026-09-17）；上线后须用 `ship_image.ps1` 重写，勿当当前镜像 digest |

**未提交（本快照时，eval 侧）：**

- 脚本：`mesh/eval/_tmesh_catalog_models.py`、`_tmesh_catalog_v2.py`、`_verify_intersect.py`；`_tmesh_harness_multi_model.py` 有改动
- 报告：`mesh/eval/reports/_tmesh_catalog_v2_*`、`_tmesh_catalog_models_*`、`_intersect_verify.json` 等

这些是**评测资产**，不进运行时镜像也可；若要在容器内复跑，需显式打进 image 或 `docker cp`（后者仅临时，不能当发布路径）。

---

## 2. 本轮已落地的运行时改动（相对「口被截断」前）

### 2.1 Mouth 截断

- 文件：`mesh/app/agent/supervisor/mouth.py`
- 默认：`MESH_MOUTH_MAX_TOKENS` 基线约 **1600**（上限 2400）；跨团队 `MESH_MOUTH_CROSS_MAX_TOKENS` 约 **2400**（上限 3200）
- 目的：复杂交叉题不再在半截列表处断掉

### 2.2 问答语料质量

- `raw_snippet`：抽取落库 → 检索/成文优先用原文片段
- issue slug 统一 `YYYY-MM-DD`；mouth / feishu_reply 防御性格式化
- claim 误拒收紧：需实质性事实 + 明确团队归因线索

### 2.3 Agent / 飞书

- 主路径仍是 Colleague + Supervisor（plan → workers → mouth → verify）
- 飞书入站/出站卡片链路可用（`feishu_api.send_message` / patch）
- **主动推送（Bot 主动找人）尚未产品化**；`presets.run_due_pushes` 只写 `preset_push_log`，注释写明「飞书推送待 Bot 接入」

---

## 3. 评测基线（catalog v2）

### 3.1 设定

| 项 | 值 |
|---|---|
| 环境 | tmesh |
| 身份 | 杜锦涛 · `ou_fd65363b8ed1e5ddb93dd56e86a35b9b` |
| 模型来源 | 后台 `model_settings.list_models`（**排除 Claude**） |
| 清单 | `x-ai/grok-4.1-fast-non-reasoning`、`MiniMax-M1`、`moonshotai/kimi-k2.6`、`qwen/qwen3.5-plus`、`gemini-2.5-flash-lite` |
| 题量 | 用户题 9 + 模拟题 10 = **19**；×5 = **95** 全部完成 |
| 并发 | `ThreadPoolExecutor` workers=6；每任务独立 `session_id` + 独立 DB 连接 |
| 覆盖脚本 | `mesh/eval/_tmesh_catalog_v2.py` |
| 主报告 | `mesh/eval/reports/_tmesh_catalog_v2_report.md` |
| 抽检 | `mesh/eval/reports/_tmesh_catalog_v2_spotcheck.md` |
| 交叉事实核对 | `mesh/eval/reports/_intersect_verify.json` + `_verify_intersect.py` |

### 3.2 Wiki 启发式总分（文风/结构，≠事实正确）

| 排名 | 模型 | wiki 均分 | 均延迟 | 均长度 | 错误 |
|------|------|-----------|--------|--------|------|
| 1 | `x-ai/grok-4.1-fast-non-reasoning` | 5.91 | ~14.5s | 390 | 0 |
| 2 | `MiniMax-M1` | 5.56 | ~30.7s | 747 | 0 |
| 3 | `moonshotai/kimi-k2.6` | 5.48 | ~101s | 315 | 0 |
| 4 | `qwen/qwen3.5-plus` | 5.13 | ~151s | 420 | 0 |
| 5 | `gemini-2.5-flash-lite` | 4.74 | ~54.8s | 481 | 0 |

**启发式推荐：** 速度+文风 → grok；备选 MiniMax。  
**注意：** MiniMax 偶发泄漏 `<think>`；kimi 极慢且交叉题易假阴性「无重合」。

### 3.3 库内事实核对（交叉名单类）

题例：「商业化团队在跟进的客户里，哪些同时也是编辑部的采访对象？」

- GPT/grok 阵营常输出的「海信、小鹏、vivo…」长名单：**与库不完全对齐**——例如 **海信** 在库内 predominantly 仅商业化、`in_both=false`（见 `_intersect_verify.json`）。
- **qwen / 部分 Gemini 路径**对「邵青 / Agent OS」等互补叙述更接近材料。
- **结论：** 上线默认模型不要只看 wiki 分；交叉题应另挂「实体×团队共现」核对或人工抽检。

### 3.4 规划器告警含义

日志里的 **supervisor plan JSON parse fail → fallback** ≠ harness 整题失败；表示 planner 回退规则路径，题仍会出答案。评测报告里已注明，勿当成 95 题有失败。

### 3.5 用户真实题清单（可复用为推送预设候选）

1. 除了品牌创意部门之外…与「设计」相关的信息？  
2. 是否有同事提及了新的公司季度或年度项目？…与品牌创意相关…  
3. 除了商业化团队之外…与商业化讨论中有重合的公司或人？  
4. 除了总裁办之外…同一公司/人被多团队接触…  
5. 列出并总结所有已经确定正在进行的跨部门协作项目。  
6. 除了硅谷BD之外…商业化团队计划在海外参与或策划的活动。  
7. 列出所有编辑部和 founder park 团队新接触的团队或人…  
8. 列出其它团队所有与硅谷BD正在/潜在同时接触的公司或人。  
9. 出海计划：base 在新加坡的 AI 硬件公司或人？

---

## 4. 与「预设 / 推送」相关的现状（实现前必读）

| 能力 | 现状 |
|---|---|
| 表 `user_ask_presets` | 已有：`scope ∈ {user,team,company}`、`schedule`、`question_template`、`target_team`、`user_id` |
| 表 `preset_push_log` | 已有：片段 + ok/error |
| API `/api/ask/presets*` | viewer 可建个人；team/company 有角色门槛；**列表是并集**，不是「个人覆盖部门」 |
| `presets.run_due_pushes` | 后台定时会跑 daily/weekly；**只落库，不发飞书** |
| 权限对齐 EDM | EDM = **owner only**（`auth.perms()["edm"]`，`auth.require(..., "owner")`） |
| 飞书主动发信 | `feishu_api.send_message(receive_id=open_id, …)` 可用；缺产品页 + 安全闸 |
| 测试白名单 | 调试用户默认含「杜锦涛」；open_id 见上 |

**缺口（下一页设计要补的）：**

1. 生效解析：有个人预设 → 只用个人；否则部门；否则公司默认（今日 Ask 前端无统一「默认题」产品面）。  
2. Owner 后台：改预设、预览受众、测试推 / 正式推。  
3. **硬闸：** 测试推送收件人强制锁定杜锦涛，禁止改名单误推全员。  
4. 正式推：二次确认 + 受众预览人数 + 全量日志。

详细产品设计见同目录：`PUSH_PRESET_ADMIN_DESIGN.md`。

---

## 5. 已知风险 / 勿踩坑

1. **禁止**用 `docker cp` 当 Agent/Runtime 发布方式；必须 `ship_image.ps1`（镜像 tag + digest + recreate）。  
2. 容器 recreate 会丢 json-file 日志（无轮转）；查问题优先 bind-mount `./data` 与业务表。  
3. 评测里 `MESH_LLM_MODEL_ANSWER` 覆盖只影响 harness 进程；不要与 prod 默认模型混谈。  
4. wiki 分高 ≠ 交叉名单正确；推送文案上线前对「名单题」做库核或人工抽检。  
5. 推送页权限必须与 EDM 同级（owner）；admin 不够。

---

## 6. 建议的下一步顺序（做完页面后）

1. 按设计落地 `/admin/push`（或 `/admin/presets`）+ 安全闸 + 解析函数。  
2. 本地 pytest：解析优先级、测试推只能打到杜锦涛、owner ACL。  
3. `ship_image.ps1 -Target tmesh` → 只测推杜锦涛 → 核对飞书卡片与 `preset_push_log`。  
4. tmesh 无误再 prod；**默认不正式全员推**，除非产品明确点「正式发送」。  
5. 选定默认 Answer 模型时：日常文风可 grok；交叉名单类可考虑 qwen 或加核对层。

---

## 7. 关键产物索引

| 路径 | 说明 |
|---|---|
| `mesh/eval/reports/_tmesh_catalog_v2_report.md` | catalog v2 总榜 |
| `mesh/eval/reports/_tmesh_catalog_v2.json` | 全量 JSON |
| `mesh/eval/reports/_tmesh_catalog_v2_spotcheck.md` | 长答案抽检 |
| `mesh/eval/reports/_intersect_verify.json` | 商业化∩编辑部库核 |
| `mesh/eval/reports/_tmesh_catalog_models_report.md` | 上一轮 catalog（含 Claude 前） |
| `mesh/eval/_tmesh_catalog_v2.py` | 可复跑 harness |
| `mesh/docs/PUSH_PRESET_ADMIN_DESIGN.md` | 推送/预设后台设计 |

---

*快照日期：2026-09-27（Asia/Shanghai）。后续改默认模型或推送上线后，在本节追加「变更条」即可，不必重开文档。*
