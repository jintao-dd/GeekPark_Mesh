# Mesh 知识图谱后台（v1）

入口：`/admin/kg`（需 editor）

## 技术栈（沿用现有）

- FastAPI + Jinja2 + 原生 CSS/JS
- 图谱：Cytoscape.js（CDN）+ ESM 模块 `static/kg/graph/`
- 路由：`app/kg/router.py`（含 `/api/graph|entity|relation|neighbors`）
- 聚合：`app/kg/service.py`
- Vue Islands：`frontend/kg-islands` → 构建产物 `static/kg/islands/`（lab：`/admin/kg/lab`）
- 升级方案：`docs/KG_ADMIN_UPGRADE_PLAN.md` · Islands：`docs/KG_ISLANDS_PLAN.md`

## 数据来源标注

| 标记 | 含义 |
|------|------|
| live | `entities` / `sources` / `issues` 等库表 |
| derived | 从已上线 `published_json.relations` 派生 |
| mock | UI 原型（任务、部分治理/外部源、Ontology 种子） |

## 页面

工作台 · 图谱探索 · 实体 · 关系 · 知识建模 · 数据接入 · 数据治理 · 任务中心 · 系统（链到现有账号/模型/Open API）
