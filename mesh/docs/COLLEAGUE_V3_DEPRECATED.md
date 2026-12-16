# colleague_v3 废弃说明（Batch5）

## 状态

**已废弃。** 产品主路径与评测一律走 **MeshSupervisor**（`MESH_SUPERVISOR=1`，默认）。

| 路径 | 何时 |
|------|------|
| Supervisor `app/agent/supervisor/` | 默认；dialogue suites / harness / 线上 |
| `colleague_v3` | 仅 `MESH_SUPERVISOR=0` 紧急回退 |
| 更旧 Controller | `MESH_COLLEAGUE_V3=0`（极端） |

## 评测约定

- dialogue suites、多问法回归、能力评测：**只跑 Supervisor**
- 勿再新增依赖 `colleague_v3.handle` 的产品质量用例
- 存量 `tests/test_colleague_v3_*.py` 仅作回退契约，不代表产品主路径

## 为何废弃

双轨并行导致行为分叉、问法特判堆积。Batch0–5 将意图/检索/成文契约收束到 Supervisor 字段（`retrieve_scope` / `need_urls` 等）。
