"""对外只读召回 API + MCP tools（给对方 AI 用）。

成文由调用方模型完成；本包只提供鉴权 + Published 检索/取条。

- REST: /api/v1/open/{health,issues,query,search,fetch}
- MCP:  POST /api/v1/open/mcp
        主工具 mesh_query（意图+周报/CRM 混检材料）；另有 mesh_search / mesh_fetch
- 本地代理: python -m app.open_api.mcp_stdio
- 文档: docs/OPEN_RECALL_API.md
"""
