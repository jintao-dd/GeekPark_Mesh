# Mesh 企业知识图谱后台 — 升级方案（基于现码）

> 范围：分析 + 分阶段计划。**本轮不执行大规模重构。**  
> 约束：保留 FastAPI + Jinja SSR、现有鉴权/Session、发布流水线；不整站 Vue；不并行引入多套图谱库。

---

## 1. 当前架构分析

### 1.1 技术栈（事实）

| 层 | 现状 |
|----|------|
| 服务端 | FastAPI，`app/main.py` `include_router(kg_admin_router)` |
| 路由 | `app/kg/router.py`，前缀 `/admin/kg`，统一 `auth.require(..., "editor")` |
| 聚合 | `app/kg/service.py`（读库 + 派生，无写接口） |
| 页面 | Jinja：`templates/kg/_shell.html` + 各业务页 |
| 样式 | `static/kg.css`（已有 `:root` Design Tokens，scoped 于 `body.kg-app`） |
| 交互 | `static/kg.js`（侧栏折叠）；`static/kg-graph.js`（IIFE + Cytoscape CDN 3.30.2） |
| 前端工程 | **无** `package.json` / Vite / Vue；非 ESM 模块化 |

### 1.2 数据真相（关键）

```
entities 表  ─────────────► 实体列表 / 详情（live）
                              │
                              ▼
issues.published_json.relations ──► 关系列表 / 图谱边（derived，启发式切分 title）
                              │
                              ▼
sources 表  ──────────────► 数据接入一部分（live）+ Notion/飞书占位（mock）
```

- **没有**独立的 `relations` / `kg_edges` 表。  
- 关系边由周报关系卡 **派生**：用 `title` 按 `·—-|/` 切成 subject/object，再猜 `type` / `confidence`。  
- 图谱实体 ID 为 `ent:` + 去空格名称（`_eid`），与 `entities.id`（整型主键）**不是同一套 ID**；派生端点可能不在 `entities` 表中，会以 `source=derived` 补节点。  
- Ontology、Tasks、部分 Sources/治理重复检测为 **mock 种子或启发式**，代码已显式打标。

### 1.3 鉴权与发布

- 与现有 admin 相同 Session + `editor`；未登录落到登录页（tmesh 冒烟已验证）。  
- 随镜像 `ship_image.ps1` 发布；KG 静态资源在 `app/static`，无需改流水线。

---

## 2. 现有能力清单

### 2.1 已完成（可用）

| 模块 | 能力 | 数据 |
|------|------|------|
| Shell | 侧栏、折叠、顶栏搜索→实体列表、面包屑、周报入口 | — |
| 工作台 | KPI、类型/关系分布、最近实体/关系/期次、告警/任务摘要 | live + derived + 部分 mock |
| 图谱 | Cytoscape 拖拽、缩放、平移、邻域聚焦弱化、类型筛选、搜索定位、cose/circle/breadthfirst、适配、侧栏摘要、链到实体详情 | derived 子图（度截断 max≈80） |
| 实体 | 列表搜索/类型筛选、详情（别名、角色、首次期、关联关系列表）、「在图谱中查看」链接 | live + 关联 derived |
| 关系 | 列表搜索/类型筛选、链到两端实体、弱关系徽章 | derived |
| 建模 | 类型/关系类型种子展示 | mock |
| 接入 | `sources` 表条目 + 外部占位 | live + mock |
| 治理 | 孤立节点、低置信关系；名称包含式「重复」 | derived + mock |
| 任务 | 状态/进度 UI | mock |
| 系统 | 链到既有账号/模型等 | 外链 |

### 2.2 API 现状

| 端点 | 方法 | 说明 |
|------|------|------|
| `/admin/kg` … 各 HTML 页 | GET | SSR |
| `/admin/kg/api/graph` | GET | JSON 图谱 |
| 实体/关系写、详情 JSON、合并、删除 | — | **不存在** |

既有周报侧有 `weak_relations` 审校 API（`main.py`），**未接到 KG 后台**。

### 2.3 图谱交互：已有 vs 缺口

| 需求 | 状态 |
|------|------|
| 拖拽 / 缩放 / 平移 | ✅ Cytoscape 默认 |
| 选择与邻域聚焦 | ✅ |
| 类型筛选 / 搜索定位 | ✅（搜索仅 Enter） |
| 布局切换 | ✅ 三种内置 |
| 节点详情联动 | ⚠️ 侧栏摘要；无 Drawer；未拉 `/entities/{id}` 富详情 |
| 边详情联动 | ❌ 未绑 `tap` edge |
| 关联展开/收起 | ❌ 仅高亮邻域，无按需加载邻居 |
| 路径探索 | ❌ |
| 关系类型筛选 | ❌ |
| 框选 | ❌ |
| 缩略导航图 | ❌ |
| URL `?focus=` | ❌ 模板有链接，**JS 未读** |
| 初始化/销毁生命周期 | ❌ 单 IIFE，无 `destroy` |
| ESM 模块拆分 | ❌ |

### 2.4 实体 / 关系产品缺口

- 无描述、结构化属性编辑、来源证据面板（证据仅关系 `body` 截断，未系统展示）。  
- 无创建/更新时间字段（表结构亦无完整审计列）。  
- 无编辑保存、删除、合并 API/UI。  
- 无关系详情页；列表「图谱」未带 `focus`/`edge` 参数。  
- 列表与图谱 ID 空间不一致时，派生节点点进实体详情可能 302 回列表。

---

## 3. 尚未完成的核心功能（按优先级）

1. **图谱产品完整度**：边详情、关系类型筛选、`focus` 深链、路径、可控展开、生命周期。  
2. **真实数据对齐**：统一实体主键策略；关系派生可追溯到周报卡；证据链；列表↔图谱一致。  
3. **详情体验**：图谱侧 Drawer 复用同一份实体/关系详情数据（HTML 片段或 JSON）。  
4. **设计系统组件化**：Drawer / Dialog / Toast / Empty / Skeleton（tokens 已有，组件缺）。  
5. **写路径**（后置）：在不破坏周报 `published_json` 语义前提下，明确「KG 可写什么」——建议先只写 `entities.kind/aliases/roles`，关系编辑仍走周报审校流。  
6. **Ontology / Tasks / 完整治理**：需后端表或任务队列；当前仅 UI 壳。

---

## 4. 前端模块拆分方案（仍 SSR，原生 ESM）

保持 Jinja 壳；复杂交互用 **原生 ES Modules**（浏览器 `type="module"`），不引入构建器（除非后续局部 Vue 岛屿）。

建议目录（实施阶段再建，本轮仅规划）：

```
static/kg/
  tokens.css          # 从 kg.css 抽离 :root（或 @import）
  shell.js            # 折叠、全局快捷键
  components/
    drawer.js
    toast.js
  graph/
    engine.js         # Cytoscape 封装：init / setData / destroy
    focus.js
    filters.js
    path.js
    detail-bridge.js  # 调 /admin/kg/api/entity|relation → Drawer
  pages/
    graph-page.js
```

原则：

- 一页一入口 module；`destroy` 在 `pagehide` / 导航前调用。  
- 图谱样式继续隔离在 `.kg-graph-stage` / 深色画布变量，不污染其它 admin。  
- CDN 仍可先用 Cytoscape；若需插件（dagre/cola）再评估 vendor 进 `static/vendor`（避免构建链）。

---

## 5. 图谱引擎选型建议

| 选项 | 结论 |
|------|------|
| **继续 Cytoscape.js** | **推荐。** 已落地；拖拽/布局/样式/扩展生态够用；与 SSR+CDN 契合。 |
| 换 AntV G6 | 仅当 Cytoscape 在路径动画、子图展开、插件上明显不够时再评估；**禁止双库并行**。 |
| three.js / 裸 WebGL | 不做主探索画布；成本与可读性不匹配。 |

增强顺序（Cytoscape 内）：

1. 边交互 + 筛选 + `focus` 深链 + Drawer  
2. Dijkstra / a* 路径高亮（自带算法即可）  
3. 按需 expand（API 返回 1-hop）  
4. 可选 `cytoscape-navigator` 或自绘 minimap  
5. `boxSelectionEnabled` + 批量操作（有写权限后再开）

---

## 6. 设计系统建设方案

### 已有

`kg.css` `:root`：`--kg-bg/surface/ink/brand/line/ok/warn/err`、圆角、字体（Switzer / Newsreader / Mono）、阴影、ease。深色画布在 graph stage 内。

### 待补（组件级，仍无业务耦合）

- Button / Input / Select / Badge（已有雏形，需统一 state：hover/focus/disabled）  
- Table 行 hover、空态、加载骨架  
- **Drawer**（实体/关系详情主容器）  
- Dialog（删除确认）  
- Toast（保存成功/失败）  
- 动效：`prefers-reduced-motion` 已在 layout 使用；Drawer/Modal 用短位移+opacity，禁止常驻闪烁  

验收：改 tokens 即可换肤；业务页不散落硬编码色值。

---

## 7. 真实 API 接入方案

### 7.1 现状标注（保持诚实）

| 数据 | 标记 | 说明 |
|------|------|------|
| 实体名/kind/aliases/roles/first_issue | live | `entities` |
| 周报关系卡 → 边 | derived | `published_json.relations` 启发式 |
| sources 素材行 | live | `sources` |
| Notion/飞书源、Ontology、Tasks、部分重复告警、增长曲线 | mock / 示意 | 不得标成 live |
| 质量分 | derived | 弱关系占比推算，非独立质检引擎 |

### 7.2 建议新增的只读 API（不改底层模型）

| API | 用途 |
|-----|------|
| `GET /admin/kg/api/graph?focus=&kinds=&rel_types=&max_nodes=` | 可筛选图谱 |
| `GET /admin/kg/api/entities/{id}` | 详情 JSON（含 relations + 证据） |
| `GET /admin/kg/api/relations/{id}` | 关系详情（两端、body、issue 链） |
| `GET /admin/kg/api/entities/{id}/neighbors` | 展开 1-hop |

### 7.3 派生关系可追溯性（不伪造）

- 每条边保留 `issue_slug`、原始 `title`、`body`、卡内索引。  
- UI 标明 **derived**，并链到 `/admin/issue/{slug}` 或读者页。  
- **不**把启发式边假装成独立 KG 存储。

### 7.4 写接口（分阶段，需产品拍板）

| 写入 | 建议 | 备注 |
|------|------|------|
| `PATCH entities` kind/aliases/roles | 可做 | 表已有字段；审计可复用 `edits` 或轻量 log |
| 直接改 published 关系 | **慎做** | 与周报版本/上线快照耦合；优先复用 `weak_relations` 审校流 |
| Ontology CRUD | 需新表 | 当前仅种子 |
| Tasks | 需任务表/队列 | 当前 mock |

未建接口前：UI 按钮禁用或标注「后端未开放」，**禁止假成功**。

### 7.5 ID 对齐（必须先做）

问题：`ent:名称` vs `entities.id`。  

建议：

- API 同时返回 `id`（稳定字符串）与 `db_id`（可空）。  
- 稳定键优先：有 `db_id` 用 `ent:db:{id}`，否则 `ent:name:{normalized}`。  
- 图谱 `focus`、详情路由、列表链接统一同一规则；迁移期兼容旧 `ent:` 链接。

---

## 8. 分阶段实施计划与验收标准

### Phase 0 — 基线加固（0.5–1 天）

- 文档化 live/derived/mock（本方案 + `KG_ADMIN.md`）。  
- 修复明显断点：`?focus=` 深链、边点击占位、关系列表跳转带 focus。  
- **验收**：从实体详情点「在图谱中查看」自动定位；控制台无报错。

### Phase 1 — 图谱交互标杆（3–5 天）★ 主投入

- ESM 拆分 `graph/engine`；init/destroy。  
- 边详情侧栏/Drawer；关系类型筛选；路径两点探索；邻域 expand（同批数据内先做，再接 neighbors API）。  
- 视觉：选中光晕克制、faded 层级、深色画布网格微调。  
- **验收**：需求清单中拖拽/筛选/搜索/布局/节点+边详情/路径至少演示通；无双库；reduced-motion 可用。

### Phase 2 — 实体/关系详情一致（2–3 天）

- `api/entities` / `api/relations`；列表页与图谱 Drawer 同源。  
- 证据：周报 slug + body 摘要；无描述字段则显示「库中无描述」而非编造。  
- **验收**：图谱与列表打开同一实体内容一致；派生节点无 db 记录时明确提示。

### Phase 3 — 设计系统与体验（2 天，可与 1/2 并行）

- Drawer/Toast/Empty/Skeleton；表格与按钮状态统一。  
- **验收**：改 3–5 个 token 全局见效；无紫蓝渐变/玻璃拟态/霓虹。

### Phase 4 — 谨慎写入（按需）

- 仅实体字段 PATCH + 权限 + 操作反馈。  
- 关系变更走现有周报弱关系流程入口，不在 KG 内静默改 `published_json`。  
- **验收**：写后列表/图谱刷新一致；失败有 Toast；无假写入。

### Phase 5 — 建模 / 治理 / 任务（后端就绪后）

- Ontology 落库或继续只读种子。  
- 治理：孤立/弱关系已有 derived；重复检测升级需明确算法后再去掉 mock 标。  
- Tasks：有真实任务源再替换 mock。  
- **验收**：凡标 live/derived 必须可指出数据来源；mock 模块文案诚实。

---

## 9. 明确不做（本升级周期）

- 整站 Vue/Vite/Element Plus 重写。  
- 同时引入 G6 + Cytoscape。  
- three.js 主画布。  
- 伪造「已接入后端」的 CRUD。  
- 改动无关的 CRM/飞书/周报制作主链路（除只读复用）。

---

## 10. 风险与依赖

| 风险 | 缓解 |
|------|------|
| 关系派生质量差 → 图谱「看起来乱」 | UI 标 derived；优先展示高置信/非弱；路径/展开按需 |
| ID 漂移 | Phase 2 前统一稳定键 |
| 写 published_json 破坏版本 | 写路径不直接碰；走审校 API |
| CDN 依赖 | 关键路径可 vendor 进 static |
| 节点过多性能 | 保持 max_nodes + 按需 expand；勿一次渲全表 |

---

## 11. 建议的下一执行动作（待你确认后开工）

1. 进入 **Phase 0 + Phase 1**：修好 `focus`、边详情、图谱模块化与路径/筛选。  
2. 并行补 **只读 JSON API**（实体/关系详情）。  
3. Phase 4 写入等产品确认「KG 可写字段」后再做。

入口现状：https://tmesh.geekpark.net/admin/kg（editor 登录）。
