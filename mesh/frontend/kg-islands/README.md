# Mesh KG Islands (Vue 3)

SSR shell stays Jinja. Vue mounts only into explicit DOM roots.

## Commands

```bash
cd mesh/frontend/kg-islands
npm install
npm run build
```

Output → `mesh/app/static/kg/islands/` (manifest + hashed assets). Commit build output so Docker `COPY app` ships islands without Node in the image.

## Dev

```bash
npm run dev
```

Open Vite URL; or use SSR lab at `/admin/kg/lab` after build.

## Entries

| Entry | Mount root | Purpose |
|-------|------------|---------|
| `smoke` | `#kg-island-smoke` | Engineering smoke test |

Graph / Entity islands come in later batches.
