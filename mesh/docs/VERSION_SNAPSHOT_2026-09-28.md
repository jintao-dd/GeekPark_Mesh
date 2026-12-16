# Mesh 版本快照 · 2026-09-28（冻结）

> **用途：** 定稿「当前这一版」Ask/Agent 能力与运行锚点；后续改动相对本基线推进。  
> **读者：** 产品 + 工程  
> **原则：** 只写已验证事实；本快照对应 **已上线** tmesh + prod 镜像。

---

## 0. 一句话结论

Colleague Agent（飞书问答）本轮已收口：**周报材料保真成文**（正文/团队/链接进 mouth）、**跨队检索不再误杀**、**同批 DB 工具串行**、**材料条数/长度大幅抬高**；答案模型钉 **deepseek/deepseek-v4.1-flash**。英文站发文清单等抽检已通过，材料层不再出现「Top-12 / 已截断」类有用信息丢失。

---

## 1. 冻结锚点（强制对齐）

| 项 | 值 |
|---|---|
| Git commit | `0893412f563fda623fb756435a5c876025c3325c` |
| short | `0893412` |
| 消息 | `fix(ask): raise material caps so real hits are not truncated` |
| 分支 | `feat/relation-pipeline-v2-embedding` |
| Image tag | `geekpark-mesh:2026-09-28-0893412f563f` |
| tmesh digest | `geekpark-mesh@sha256:b99812cc083b9534de093218b6f0497344aa8181bcefd1fb9ec70fe5196a7ce7` |
| prod digest | `geekpark-mesh@sha256:e23b3dc9e3f70fa8ebb4cfe7e46bf53fb1608ddc0124bb0898e34bbc3a16a84c` |
| tmesh | https://tmesh.geekpark.net · `REPRO_STATUS=PASS` |
| prod | https://mesh.geekpark.ai · `REPRO_STATUS=PASS` |
| Answer 模型 | `deepseek/deepseek-v4.1-flash`（库内 `model_settings` task=answer） |
| Vector / Embedding | OFF（基线默认） |
| 本地 REPRO 文件 | `eval/reports/ENV_REPRO_BASELINE.tmesh.json` · `ENV_REPRO_BASELINE.prod.json`（与本镜像同步） |

**回滚 / 对齐：** 必须用同 tag 的 `ship_image.ps1` recreate，禁止把 `docker cp` 当发布。

---

## 2. 本冻结包含的关键运行时改动

相对上一版快照 / 期号对齐前，已上线 commit 链（节选）：

| commit | 内容 |
|--------|------|
| `bda164f` | 引用期号与往期展示日期对齐 |
| `b802e81` | hydrate 正文/团队进材料；周报题剥离多余 feishu 扩检 |
| `7654824` | 同批 `ask.published` 串行（修空召回竞态）；材料显式 `链接:` |
| `76cce45` | `ask.published` 允许跨队 `team=`（取消误伤的 `team_scope_bypass`） |
| `0893412` | 材料上限抬高：条数 48、单条 2500、mouth 总量 48k；去掉材料「已截断」标记 |

### 2.1 材料保真口径（冻结）

| 项 | 冻结值 |
|----|--------|
| materials max_items | 48 |
| 单条正文 | ≤2500 |
| search/item_facts 进上下文 | ≤2500 |
| mouth `_MATERIAL_CAP` / `_SNIPPET_CAP` | 48000 / 16000 |
| worker envelope text | ≤48000 |

内部系统原则：**真实命中优先全量进材料**；仅保留极端安全上限。飞书卡片展示上限（约 12k）仍属展示层，不回砍材料。

### 2.2 权限口径（冻结）

- 已上线周报 = 全公司可读；`team_focus` 是默认关注提示，**不是**硬 ACL。  
- `ask.published` / `ask.relations_summary` 允许 planner 带任意队桶过滤。  
- draft/raw、issue slug 绕过仍拦截。

---

## 3. 抽检结论（冻结时）

- 英文站「都发了什么文章」：6 篇正式英文稿均入答案；Microduck/Unitree 有链；Notta/Insta360/MiniMax/Genspark **标题在答案中**、库内无 URL 故无 Markdown 链（数据缺口，非成文漏答）。  
- 材料探针：英文站 19/19 条进材料、未触顶；视频号 40/40 未触顶。  
- 抬上限后新问答答案正文无「已截断 / 已保留前段」标记。

---

## 4. 已知缺口（不阻断本冻结）

1. 部分英文站发文条目未存 `https://about.geekpark.net/...` URL → 答案只能出标题。  
2. 本地工作区另有未提交改动 / eval 脚本与 reports（**不进本冻结运行时镜像**）。  
3. Answer 模型在 DB 中配置；镜像 recreate 后若库被重置需再执行 `eval/_switch_answer_model.py` 钉 deepseek。

---

## 5. 冻结后约定

- **默认不**在本基线上继续做材料截断类回调。  
- 新需求另开 commit；上线仍走 tmesh → prod `ship_image.ps1`。  
- 质量对比以本 commit + 上表 digest 为「当前生产版」。
