# Siteplan Studio (`cq_siteplan`)

Central multi-plan property floor plan registry and CAD-lite editor (`siteplan.v1`) for homelab applications.

![Siteplan Studio](screenshot.png)

## Architecture

`cq_siteplan` owns **property geometry only** — lots, outdoor zones, multi-building footprints, multi-story floors (with optional smaller per-level footprints and lower-roof hatches), walls/doors/windows, overlapping zones, and fixtures.

Each consumer application (such as `chains-automation` and `cq_homenet`) owns its own **devices, spatial placements, filters, and live interactive overlays**:

```
                     ┌──────────────────────────────┐
                     │        cq_siteplan           │
                     │  Multi-plan SQLite registry  │
                     │  CAD-lite editor UI (Svelte) │
                     └──────┬────────────────┬──────┘
              ETag + Bearer │                │ ETag + Bearer
              (read token)  │                │ (read token)
                            ▼                ▼
               ┌──────────────────┐  ┌──────────────────┐
               │ chains-automation│  │    cq_homenet    │
               │ (SolidJS 2 + Go) │  │ (Svelte 5 + Py)  │
               │ • Smart devices  │  │ • Network gear   │
               │ • Live controls  │  │ • Cable overlays │
               │ • Climate tint   │  │ • Role filters   │
               └──────────────────┘  └──────────────────┘
```

## Features

- **Multiple named plans** (e.g. `home`, `cabin`, `office`) with one marked **default** (`GET /api/v1/plan` aliases the default plan).
- **50-revision history** per plan with one-click restore.
- **Metric CAD-lite editor**: polygon building footprints, custom per-level footprints, walls with exact meter length, doors/windows/passages, overlapping nested zones, stairs/racks/furniture fixtures, viewport-pinned X/Y metric rulers, live cursor crosshair guides, and blueprint image tracing/calibration.
- **Zero-dependency TypeScript core** (`web/src/siteplan/`) with a shared architectural SVG base renderer (`renderArchitecturalDefs` + `renderArchitecturalBaseSvg`) reusable across Svelte, SolidJS, React, or vanilla JS.

---

## Configuration & Auth

| Environment Variable | Description |
| --- | --- |
| `SITEPLAN_DB` | Path to SQLite database (default: `./siteplan.sqlite3`, container: `/data/siteplan.sqlite3`) |
| `SITEPLAN_ADMIN_TOKEN` | Admin token for browser sign-in (`POST /api/v1/session`, 30-day `HttpOnly` cookie) and write API calls |
| `SITEPLAN_READ_TOKEN` | Read-only bearer token for consumer apps (`GET /api/v1/plan`, `GET /api/v1/plans/{id}`) |
| `SITEPLAN_ORIGIN` | Public origin behind a reverse proxy (e.g. `https://siteplan.k8s.int.kotelett.no`) for same-origin CSRF checks |
| `SITEPLAN_PUBLIC_READ` | Set to `1` to allow unauthenticated reads (optional; disabled by default) |
| `SITEPLAN_INSECURE_COOKIE` | Set to `1` for local HTTP development without TLS |

Browser writes authenticated by session cookie require the `X-Siteplan-Write: 1` header and a matching `Origin`. Bearer-token API clients bypass cookie CSRF checks.

---

## HTTP API

| Method | Path | Auth | Description |
| --- | --- | --- | --- |
| `GET` | `/api/v1/plan` | Reader | Fetch the **default** plan envelope (`ETag` / `If-None-Match` → `304`) |
| `GET` | `/api/v1/plans` | Reader | List all plans (`id`, `name`, `is_default`, `revision`, `etag`, `updated_at`) |
| `GET` | `/api/v1/plans/{plan_id}` | Reader | Fetch a specific named plan envelope (`ETag` / `304`) |
| `PUT` | `/api/v1/plans/{plan_id}?set_default=bool` | Admin | Create or update a plan (validates `siteplan.v1` schema & appends revision history) |
| `POST` | `/api/v1/plans/{plan_id}/default` | Admin | Mark `plan_id` as the default plan |
| `DELETE` | `/api/v1/plans/{plan_id}` | Admin | Delete a plan (promotes another plan to default if needed) |
| `GET` | `/api/v1/plans/{plan_id}/history` | Reader | List saved revisions (up to 50) |
| `POST` | `/api/v1/plans/{plan_id}/restore/{revision}` | Admin | Restore a previous revision |
| `GET` | `/health/live`, `/health/ready` | Public | Liveness and SQLite readiness probes |

Interactive OpenAPI docs are available at `/api/v1/docs`.

---

## Integrating with Consumer Applications

Both **`chains-automation`** (Go + SolidJS 2) and **`cq_homenet`** (Python/FastAPI + Svelte 5) integrate with `cq_siteplan` using the same three-part pattern:

### 1. Backend: Sync & Cache with Offline Fallback

Configure your consumer app with three environment variables (matching `HOMENET_SITEPLAN_*` and `CHAINS_SITEPLAN_*`):

```bash
<APP>_SITEPLAN_URL=http://siteplan.siteplan.svc.cluster.local:8080   # or .../api/v1/plans/<plan_id>
<APP>_SITEPLAN_PUBLIC_URL=https://siteplan.k8s.int.kotelett.no        # used for "Edit map ↗" links
<APP>_SITEPLAN_TOKEN=<SITEPLAN_READ_TOKEN>
```

Recommended sync behavior:
- If `<APP>_SITEPLAN_URL` does not already contain `/api/v1/`, append `/api/v1/plan` (tracks whichever plan is marked default). Point to `/api/v1/plans/<plan_id>` to pin a specific property.
- Send `Authorization: Bearer <token>` and `If-None-Match: <cached_etag>`.
- On `304 Not Modified`, keep the cached plan and refresh the check timestamp (e.g. 30s TTL, bypassed on explicit `POST .../sync`).
- On `200 OK`, parse `{ id, name, revision, updated_at, plan }`, verify `plan.format === "siteplan"` and `plan.version === 1`, and persist it in your app's local database (e.g. SQLite `siteplan_cache` / `floorplans`).
- On network/upstream error, **serve the cached local copy** with `stale: true` so your app remains fully usable if `cq_siteplan` is restarting.
- Return `editor_url: "<PUBLIC_URL>/?plan=<plan_id>"` so admin/operator UIs can render an **Edit map ↗** button that opens the exact plan in Siteplan Studio.

### 2. Data Model: App-Owned Device Spatial Placements

Store device coordinates in your own app's database alongside your existing location hierarchy:

```json
{
  "level_id": "lvl:house-0",
  "x_m": 3.2,
  "y_m": 2.6,
  "z_m": 2.4,
  "mount": "ceiling"
}
```

- `x_m`, `y_m` are in **level-local meters** (building-local for indoor levels, site-local for outdoor levels).
- `z_m` (optional elevation in meters) orders co-located devices on shelves/racks top-to-bottom.
- `mount` (optional): `floor`, `desk`, `shelf`, `rack`, `wall`, `ceiling`, `outdoor`.
- Zone paths use dotted segments compatible with `chains-automation` ADR 0004 (e.g. `["House_ground", "livingroom", "media_bench"]`).

### 3. Frontend: Shared Base Renderer + Custom Overlays

Sync the zero-dependency TypeScript core (`schema.ts`, `geometry.ts`, `svg.ts`, `siteplan.test.ts`) into your app's `src/siteplan/` directory:

```sh
./scripts/sync-siteplan-core.sh
```

Then render the architectural base map inside your own interactive `<svg>` and layer your app's reactive pins, controls, and filters on top in the exact same metric coordinate space:

```ts
import { renderArchitecturalDefs, renderArchitecturalBaseSvg } from './siteplan/svg.ts';
import { clusterPlacedItems, localToSite, resolveOverlappingZones } from './siteplan/geometry.ts';

// 1. Put <defs> in your SVG:
const defsMarkup = renderArchitecturalDefs('myapp');

// 2. Render the architectural base layer (lot, buildings, lower-roof hatches, rooms, walls, fixtures):
const baseMarkup = renderArchitecturalBaseSvg(plan, {
  defsPrefix: 'myapp',
  scope: 'overview',        // 'overview' or a building.id
  ordinal: 0,               // 0 = 1st floor, 1 = 2nd floor, -1 = Basement
  levelId: null,            // set when viewing a single building level
  showDimensions: true,
  showZones: true,
  showOnionSkin: false,
  zoneTints: { /* optional zoneId -> color, e.g. room temperature heatmap */ },
});

// 3. Transform indoor pins to site coordinates when in 'overview' scope:
const [siteX, siteY] = localToSite([sp.x_m, sp.y_m], building);

// 4. Cluster co-located devices (shelves/racks) sorted top-to-bottom by z_m:
const clusters = clusterPlacedItems(placedItems, 0.45);

// 5. On click-to-place, detect all overlapping zones at (x_m, y_m):
const candidates = resolveOverlappingZones(plan, levelId, xM, yM);
```

Clickable building pills and roof silhouettes in the base SVG carry `data-open-building="<building_id>"` so a single click handler on your `<svg>` can drill into any building.

---

## Local Development

```sh
# Backend tests
uv run pytest -v

# Frontend tests, type-check, and production build
npm --prefix web install
npm --prefix web test
npm --prefix web run check
npm --prefix web run build

# Run locally (no auth required when tokens are unset)
SITEPLAN_INSECURE_COOKIE=1 uv run uvicorn siteplan_app.api:app --reload --port 8080
```

## Docker Build

```sh
docker build -t registry.k8s.int.kotelett.no/siteplan:latest .
docker push registry.k8s.int.kotelett.no/siteplan:latest
```
