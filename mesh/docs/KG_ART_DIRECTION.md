# Mesh KG — Art Direction

**Product:** Mesh KG  
**Positioning:** Enterprise Spatial Intelligence  
**Direction:** Spatial Intelligence × Swiss Editorial × Quiet Luxury

## Feeling

精致 · 克制 · 现代 · 专业 · 轻盈 · 有空间感

Open Mesh KG and it should feel like an intelligence workspace — not an admin template with green paint.

## Principles

1. **Space before chrome** — structure with whitespace, type, and subtle dividers; not equal cards and borders everywhere.
2. **One focus plane** — the graph canvas is the dark spatial stage; chrome around it stays warm, quiet, light.
3. **Progressive disclosure** — hide edge labels and secondary facts until hover / select / focus.
4. **Stable geometry** — expand must not reshuffle the whole graph; camera moves, nodes arrive.
5. **Honest data** — live / derived / mock stay labeled; never costume mock as KPI truth.
6. **Motion serves meaning** — short, eased, interruptible; honor `prefers-reduced-motion`.

## References (idea, not clone)

Apple spatial calm · Linear density & type · Arc lightness · Premium data viz restraint.

## Anti-patterns

Admin template grids · Element-default skins · purple/blue washes · neon glow · stacked equal KPI cards · glass kits · decorative blobs · continuous looping canvas FX.

## Surfaces

| Zone | Treatment |
|------|-----------|
| Shell / lists | Warm paper `#F6F5F1` → `#FFFFFF`, ink `#1C2420` |
| Brand | Mesh green `#174B3D` / soft `#5D9277` |
| Accent | Warm gold `#A6843A`, slate `#5B6E78` (low sat) |
| Graph stage | Near-black `#0A100E` with hairline grid, soft vignette |
| Inspector | Light sheet floating on stage edge, not a second dashboard |

## Type

- Display: Newsreader (editorial titles)
- UI: Switzer + Noto Sans SC
- Data: JetBrains Mono for counts / IDs only

Hierarchy: display title → section label (small caps / tracking) → body → mono meta.

## Motion tokens

| Token | Duration | Use |
|-------|----------|-----|
| `--kg-motion-micro` | 120ms | hover, press |
| `--kg-motion-ui` | 220ms | tabs, filters, tool state |
| `--kg-motion-panel` | 300ms | inspector enter/exit |
| `--kg-motion-camera` | 280–520ms | graph pan/zoom (distance-scaled in JS) |
| Ease | `cubic-bezier(0.22, 1, 0.36, 1)` | default |
| Ease out | `cubic-bezier(0.16, 1, 0.3, 1)` | exits |

## Graph rules

- Node size ∝ degree (capped); shape encodes kind.
- Default: edges quiet, labels off; hover reveals local star; select fades the rest.
- Expand: radial placement from focus; **no full-graph re-layout**.
- Toolbar: floating, iconic, stateful — not a row of equal buttons above the page.
- Minimap: quiet instrument, bottom-left of stage.
