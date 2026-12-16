# Graph Explorer 产品体验升级交付（v2）

## 改造前后对比

| | Before（`?legacy=1`） | After（默认 Island v2） |
|---|---|---|
| 截图 | [`shots/graph-explorer-before-legacy.png`](shots/graph-explorer-before-legacy.png) | [`shots/graph-explorer-after-island-v2.png`](shots/graph-explorer-after-island-v2.png) |
| 工具栏 | 顶部玻璃浮条 | 底部仪器栏 + 分组标签（筛选 / 布局 / 探索） |
| 画布 chrome | 玻璃 identity / metrics 胶囊 | 发丝线分隔的编辑式标题与计数 |
| 模式 | 隐式 pathMode | 显式 `Navigate` / `Path` / `Busy` |
| Inspector | 旧 panel 字符串 | 统一契约 + Swiss paper（Overview 头栏） |
| Cytoscape | CDN 3.30.2 | npm bundle；更克制的选中/淡出/边标签披露 |

聚焦态补充：[`shots/graph-explorer-after-focus.png`](shots/graph-explorer-after-focus.png)

## 实际修改文件

- `mesh/frontend/kg-islands/src/features/graph/graph-explorer.css` — Island 产品表面
- `mesh/frontend/kg-islands/src/features/graph/graphTheme.ts` — 节点/边/选中态
- `mesh/frontend/kg-islands/src/features/graph/GraphToolbar.vue` — 工具栏分组
- `mesh/frontend/kg-islands/src/islands/GraphExplorerIsland.vue` — 结构与模式指示
- `mesh/frontend/kg-islands/src/features/inspector/*` + `inspector-surface.css` — 编辑排版 Inspector
- `mesh/frontend/kg-islands/src/entries/graph.ts` — 引入产品 CSS
- `mesh/app/templates/kg/graph.html` — 挂载高度
- `mesh/app/static/kg/islands/assets/graph-*` — 构建产物

## 交互说明（相对旧版）

- 工具栏下沉到画布底部，为图谱留出第一视觉平面。
- 模式徽章居中显示 navigate / path / busy。
- Inspector 顶栏固定 eyebrow + 标题；概览用发丝线统计条而非等权卡片堆。
- 悬停卡 / toast / path chip 统一纸面材质；边标签仍按 zoom / 选中渐进显示。
- 展开仍为局部径向，不整图 re-layout；编辑属性保持禁用提示。

## 功能回归（tmesh 真数据）

| 能力 | 结果 |
|---|---|
| 默认走 Island（无 CDN cy / 无 legacy main） | PASS |
| `?legacy=1` 互斥回滚 | PASS |
| SSR bootstrap + 真图 25 nodes / 19 edges | PASS（截图可见） |
| live / derived 计数 | PASS |
| 搜索 / 筛选 / 布局 / 展开 / 折叠 / 路径 / 适配 / 重置 / 全屏 | 入口保留（工具栏全量） |
| Inspector Overview / Entity / Relation 契约 | PASS（结构） |
| Playwright pageerror | 0 |

## 部署

- commit: `6100274`
- tmesh image: `geekpark-mesh:2026-12-10-61002744614e`
- URL: https://tmesh.geekpark.net/admin/kg/graph
- rollback: https://tmesh.geekpark.net/admin/kg/graph?legacy=1
- prod: 未发
