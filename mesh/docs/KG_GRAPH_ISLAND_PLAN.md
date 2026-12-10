# Mesh KG Phase 2 — Graph Explorer + Inspector

> 状态：**实施中（Step A–C 已落地）**。Cytoscape npm + Graph Island + Inspector 契约 + legacy 互斥回滚；Pinia 暂缓；编辑禁用。  
> 约束：SSR / Session / API / Cytoscape 保留；Design System + Motion 复用 Phase 1；不引入 Element Plus；不用 Mock 冒充业务数据。

---

## 1. 当前实现分析（基于现码）

### 1.1 分层现状

| 层 | 位置 | 职责 | 问题 |
|----|------|------|------|
| SSR 壳 | `templates/kg/graph.html` | 画布 DOM、工具栏 HTML、SSR 注入 `#kgGraphData` | 壳与交互 DOM 强耦合；`kgx-*` 与 `kg-*` 双轨 |
| 页面编排 | `static/kg/graph/main.js` (~500 行) | 选中/路径/展开/全屏/深链/toast | **闭包状态机**；无显式模式枚举；易冲突 |
| 图引擎 | `engine.js` | Cytoscape init/focus/path/expand/collapse/filter | 可保留为 TS 包装核心 |
| 详情 UI | `panel.js` | `innerHTML` 拼 overview/node/edge | **无法复用到实体列表**；无组件化 |
| 辅助 | `api.js` / `theme.js` / `minimap.js` / `util.js` | fetch、配色、缩略图 | API 契约清晰，宜原样迁 TS |
| Vue 基础 | `frontend/kg-islands` | smoke island、KgDrawer/Toast/Button… | 尚未接入图谱 |

### 1.2 已有能力（可迁移，勿推倒）

- 拖拽 / 缩放 / 平移（Cytoscape）
- 邻域聚焦 + faded
- 悬停放大 + hover card
- 类型/关系筛选、布局切换、搜索定位
- 稳定展开（局部径向，非整图 re-layout）
- 折叠展开节点、路径模式（Dijkstra）
- 全屏、minimap、深链 `?focus=`
- 侧栏 overview / entity / relation（字符串模板）
- API：`/admin/kg/api/graph|entity|relation|neighbors`

### 1.3 缺口（本阶段要对齐）

- **统一 Inspector**：图谱侧栏 ≠ 实体详情页；契约不一致
- **状态冲突**：`pathMode` 与 select/hover 混在事件里，无单一状态机
- **标签避让**：仅靠 zoom 显隐边标签，节点标签碰撞未系统处理
- **Motion**：token 有，但未统一驱动 inspector/camera/layout
- **Design System**：图谱仍大量手写 DOM class，未吃 Phase 1 组件
- **属性编辑入口**：可做 UI 入口，**写 API 仍未开放** → 入口禁用并标注，不假写

### 1.4 数据契约（必须保持）

**Graph payload**（`build_graph`）  
`nodes[]`: `id, name, kind, kind_label, color, size, degree, aliases?, first_issue?, roles?, source(live|derived)`  
`edges[]`: `id, source, target, type, type_label, label, title, body, confidence, weak, issue, issue_label, source_name, target_name, data_source`  
`meta`: counts + `focus` + `data_note`

**Entity API** → `{ ok, entity }`（含 `relations[]`）  
**Relation API** → `{ ok, relation }`  
**Neighbors API** → `{ ok, center, nodes, edges, meta }`

Island 内用 TypeScript interface 固化上述字段；**不改后端形状**（除非缺字段再最小扩展）。

---

## 2. 新的组件结构

### 2.1 Vite 入口

```
src/entries/graph.ts          # mount #kg-island-graph
src/islands/GraphExplorerIsland.vue
```

Jinja `graph.html` 缩成：壳 + `#kg-island-graph` + SSR bootstrap JSON + island script（manifest）。  
旧 `static/kg/graph/*.js` **保留一个版本周期**作回滚；默认走 Island。缺 manifest 时降级到旧 ESM（或空态提示）。

### 2.2 目录（拟）

```
src/
  islands/GraphExplorerIsland.vue
  features/graph/
    GraphStage.vue          # #cy 容器 + overlays
    GraphToolbar.vue        # 悬浮工具栏（复用 KgButton/Input/Select）
    GraphHoverCard.vue
    GraphMinimap.vue
    GraphStatusToast.vue    # → KgToast
    GraphEmptyOverlay.vue
    useCytoscapeEngine.ts   # 包装现 engine 逻辑（TS 移植）
    useGraphCamera.ts       # cameraDuration + reduced-motion
    graphTheme.ts           # 自 theme.js
    graphApi.ts             # 自 api.js
    types.ts                # Node/Edge/Meta DTOs
  features/inspector/
    KgInspector.vue         # 统一壳：header / body / footer actions
    EntityInspector.vue
    RelationInspector.vue
    InspectorOverview.vue   # 图谱未选中时的概览
    EvidenceBlock.vue       # 来源期次 + body
    RelatedList.vue         # 关联实体/关系列表
    inspectorTypes.ts       # InspectorTarget 契约
    useInspector.ts         # openEntity / openRelation / close
  stores/                   # 仅本岛内；先用 provide/inject 或轻量 store
    graphSession.ts         # 见 §3；本阶段可用 reactive module，暂缓 Pinia
  components/ui/*           # Phase 1 已有，强制复用
  motion/*                  # Phase 1
```

### 2.3 统一 Inspector 契约

```ts
type InspectorTarget =
  | { kind: "none" }
  | { kind: "overview"; summary: GraphSummary }
  | { kind: "entity"; id: string; data?: EntityDetail; loading?: boolean; error?: string }
  | { kind: "relation"; id: string; data?: RelationDetail; loading?: boolean; error?: string };

type InspectorOpenSource = "graph-node" | "graph-edge" | "entity-list" | "deep-link" | "history";
```

- **同一** `KgInspector` + `EntityInspector` / `RelationInspector`
- 图谱与（后续）实体列表都 `openEntity(id, source)`
- 证据区只展示真实 `issue` / `body` / `data_source`；无则诚实空态
- 「编辑属性」按钮：`disabled` + tooltip「写入 API 未开放」——不假成功

---

## 3. 状态管理方案

### 3.1 原则

- Cytoscape = **几何与渲染源**（positions、elements）
- Vue = **交互意图与 UI 状态**
- 禁止 panel 字符串与 cy 事件各写一套选中逻辑

### 3.2 显式模式（消除冲突）

```ts
type GraphMode = "navigate" | "path" | "busy";
```

| 模式 | 允许 | 禁止 |
|------|------|------|
| navigate | select、hover、expand、filter、layout | — |
| path | 仅点选两端；第二次完成后回 navigate | expand/layout 可排队或禁用 |
| busy | 展开/拉取 neighbors 中 | 新的 path/layout |

用单一 `selection: { nodeId?, edgeId? }`；path 用 `path: { a?, b? }` 独立字段。  
切换 mode 时统一 `clearTransientUi()`（hover card、path chip）。

### 3.3 本阶段是否上 Pinia？

**默认不上。** Island 单根，用：

- `provide/inject` 的 `graphSession`（reactive）
- 或 `src/stores/graphSession.ts` 模块单例

等 Entity Manager Island 要与图谱 **跨挂载共享 Inspector 状态** 时再引入 Pinia（Phase 2 末或 Batch 2）。

### 3.4 数据流

```
SSR JSON (#kgGraphBootstrap)
    ↓
engine.init(elements)
    ↓
user event → graphSession (mode/selection)
    ↓
engine.focus* / expand
    ↓
inspector.open*(id) → graphApi.fetch* → Entity/RelationInspector
```

---

## 4. API 复用方案

| 能力 | 端点 | Island 用法 |
|------|------|-------------|
| 初始图 | SSR `build_graph` 嵌入 JSON | 首屏零请求 |
| 刷新/筛 | `GET /api/graph?...` | 可选；工具栏硬筛仍可客户端 filter |
| 实体详情 | `GET /api/entity?id=` | Inspector |
| 关系详情 | `GET /api/relation?id=` | Inspector |
| 展开 | `GET /api/neighbors?id=` | expand；稳定几何策略保留 |
| 深链 | `?focus=` | mount 后 `openEntity` + `focusNode` |

实现：`graphApi.ts` 从现 `api.js` 平移；`credentials: "same-origin"`。  
鉴权失败 → Inspector error + toast；不静默假数据。

**本阶段不新增写 API。**

---

## 5. Motion / Design System 用法（强制）

| 场景 | 规范 |
|------|------|
| Inspector 切换 | `Transition name="kg-m-drawer"` 或 panel fade；`prefersReducedMotion` → 1ms |
| Toast | `KgToast` |
| 工具栏按钮 | `KgButton` / `KgSelect` / `KgInput` |
| 镜头 | `cameraDurationMs(distance)` |
| 展开 | 仅新节点 `position` animate；**禁止**整图 cose 重算 |
| 布局切换 | 用户显式点击才 `runLayout`；busy 锁 |
| 标签 | zoom 阈值 + 选中/悬停强制显示；碰撞：低 zoom 隐藏非选中 label（cytoscape style），不做重型 label layout 库 |

视觉：继续 Art Direction（深色 stage、轻工具栏、纸感 inspector）；组件只吃 `--kg-*`。

---

## 6. 分阶段迁移计划（确认后执行）

### Step A — 契约与引擎 TS 化（0.5–1d）

- `types.ts` + `graphApi.ts` + `useCytoscapeEngine.ts`（从 engine.js 移植，行为对齐）
- 单测/手测：init、focus、path、expand 稳定、destroy

**验收：** Lab 或临时 mount 可驱动 cy，无回归。

### Step B — Inspector 先行（1d）★

- `KgInspector` + Entity/Relation/Overview/Evidence
- 在 Lab 用真实 `api/entity` / `api/relation` 联调
- Design System 组件复用

**验收：** 浏览器打开 lab/inspector demo；live/derived 标注正确；无 Mock 实体。

### Step C — GraphExplorerIsland 替换页面（1.5–2d）

- `GraphToolbar` / Stage / Hover / Minimap / Status
- `graph.html` 改为 island 挂载；bootstrap JSON
- 状态机 mode/selection；深链 focus
- 旧 `kg-graph` ESM 保留开关 `?legacy=1` 或文件旁路一周

**验收：** tmesh 登录后 `/admin/kg/graph`：真实图数据；悬停/选中/展开/路径/筛选/布局/全屏/Inspector；控制台无错；SSR 其他页不受影响。

### Step D — 打磨与浏览器验收（0.5–1d）

- 1440 / 1920 截图对照 Art Direction
- reduced-motion
- 连续狂点 path/expand 无状态卡死
- ship tmesh；**不默认 prod**

### 明确不做（本阶段）

- 实体/关系列表页全面 Island 化（Batch 2；可预留 `openEntity` 事件名）
- 工作台重做
- 写实体/改关系
- 换 G6 / 上 Pinia（除非 Step C 后跨页刚需）

---

## 7. 风险与回滚

| 风险 | 缓解 |
|------|------|
| Island 构建失败 | manifest 缺失 → 提示或 `legacy` ESM |
| cy 与 Vue 双源选中 | 只允许 session 写 selection，cy 只读反馈 |
| 包体变大 | graph entry 独立 chunk；cytoscape 仍 CDN 全局注入（与现一致） |
| 设计又分叉 | PR 检查：禁用新硬编码色；必须用 tokens/ui |

回滚：Jinja 改回旧 script 标签；island 产物可留着不影响。

---

## 8. 请确认的决策点

1. **Cytoscape 加载**：继续 CDN 全局 `window.cytoscape`（推荐，少改），还是 npm 打进 island？（包体↑）  
2. **缺 island 时**：降级旧 ESM，还是只显示「请构建 islands」？  
3. **Pinia**：本阶段同意「单岛 reactive、暂缓 Pinia」？  
4. **编辑按钮**：禁用占位是否可接受（直到写 API）？

确认以上后，按 Step A→D 实施；每步浏览器验证再进入下一步。
