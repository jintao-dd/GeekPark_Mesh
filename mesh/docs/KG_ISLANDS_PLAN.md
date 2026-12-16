# Mesh KG — SSR + Vue Islands 实施计划（本轮）

## 目标

建立可演进的前端工程基础，**不重写 Graph Explorer，不批量迁业务页**。

## 约束

- FastAPI + Jinja SSR / Session / `editor` 权限不变
- API 仍 same-origin cookie
- 构建产物进 `app/static/kg/islands/`（随现有 `COPY app` 进镜像）
- 源码在 `frontend/kg-islands/`（**不进** Docker 上下文；镜像只带构建结果）
- 构建失败或缺 manifest 时：SSR 页照常，Island 容器空挂（降级）
- **不**引入 Element Plus 默认主题；**本轮不**引入 Pinia

## 本轮交付

1. Vite + Vue 3 + TS 工程
2. Design tokens 复用 `app/static/kg/tokens.css`
3. 基础 UI 组件骨架（Button / Badge / Drawer / Toast / Empty / Loading）
4. Motion 工具模块（duration tokens + reduced-motion）
5. 最小 Island：`smoke` 挂载测试页 `/admin/kg/lab`
6. Jinja 读取 `manifest.json` 注入 hashed 资源
7. 本地 `npm run build` + 现有 KG 路由冒烟

## 后续批次（不在本轮）

- Batch 1: Graph Explorer + Inspector Island
- Batch 2: Entity / Relation Manager Islands
- Batch 3: 其他高交互页；工作台等继续 SSR

## 风险控制

| 风险 | 缓解 |
|------|------|
| 哈希文件缓存 | Vite manifest + query/`?v=` 短 sha |
| 旧页挂死 | 仅 lab 挂载；缺文件不抛 SSR 错 |
| 双框架抢 DOM | 一 Island 一 mount 根；禁混管 |
| 设计第三套皮 | 只消费 `--kg-*` CSS variables |
