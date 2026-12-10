# Mesh 知识图谱后台（v1）

入口：`/admin/kg`（需 editor）

## 技术栈（沿用现有）

- FastAPI + Jinja2 + 原生 CSS/JS
- 图谱：Cytoscape.js（CDN）
- 路由：`app/kg/router.py`
- 聚合：`app/kg/service.py`

## 数据来源标注

| 标记 | 含义 |
|------|------|
| live | `entities` / `sources` / `issues` 等库表 |
| derived | 从已上线 `published_json.relations` 派生 |
| mock | UI 原型（任务、部分治理/外部源、Ontology 种子） |

## 页面

工作台 · 图谱探索 · 实体 · 关系 · 知识建模 · 数据接入 · 数据治理 · 任务中心 · 系统（链到现有账号/模型/Open API）
