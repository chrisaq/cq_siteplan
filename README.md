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
| `SITEPLAN_DEVELOPMENT` | Explicitly allow anonymous local administration only when both tokens are absent. Never enable on a shared deployment. |
| `SITEPLAN_DB` | Path to SQLite database (default: `./siteplan.sqlite3`, container: `/data/siteplan.sqlite3`) |
| `SITEPLAN_ADMIN_TOKEN` | Admin token for browser sign-in (`POST /api/v1/session`, 30-day `HttpOnly` cookie) and write API calls |
| `SITEPLAN_READ_TOKEN` | Read-only bearer token for consumer apps (`GET /api/v1/plan`, `GET /api/v1/plans/{id}`) |
| `SITEPLAN_ORIGIN` | Public origin behind a reverse proxy (e.g. `https://siteplan.k8s.int.kotelett.no`) for same-origin CSRF checks |
| `SITEPLAN_PUBLIC_READ` | Set to `1` to allow unauthenticated reads (optional; disabled by default) |
| `SITEPLAN_INSECURE_COOKIE` | Set to `1` for local HTTP development without TLS |

Browser writes authenticated by session cookie require the `X-Siteplan-Write: 1` header and a matching `Origin`. Bearer-token API clients bypass cookie CSRF checks.

---

## Editing and deployment

**Save draft** and Ctrl+S save one shared admin draft per existing property.
**Publish** saves the draft first, previews the impact on IDs and location paths,
then asks before publishing a new revision. Cancelling leaves the draft saved.
Opening an existing plan shows published geometry. Resume draft to edit it.
Creating a new property, direct PUT, restore and default changes take effect
immediately. Download work before leaving an editor that reports a conflict.
Discarding a draft permanently deletes the unpublished copy.

Open a floor with `/?plan=home&level=lvl:house-1` or use
`/?plan=home&zone=z-h1-office`. Detect rooms expects closed walls joined at
endpoints. Split walls at junctions first. Copying a story assigns new IDs and
clears stair destinations. The measurement report uses footprint area and uniform
ceiling height. Blueprint persistence is opt-in, browser-local, keyed by property
and level, and subject to browser storage limits. Remove saved traces before
sharing a browser profile. They survive sign-out and server-side deletion.

### Upgrade sequence

1. Back up the Siteplan and HomeNet SQLite databases. Check the target
   property in HomeNet before its first sync. Existing placements inherit
   the first synchronized property. Run HomeNet's Alembic upgrade through
   `0007_property_placements` and deploy updated consumers first.
2. Configure an admin token for Studio and a separate read token for consumers.
   Read-only deployments can omit the admin token. Without tokens the service
   requires explicit public read or development mode.
3. Start Siteplan. Startup adds draft and consumer tables and unique indexes
   on defaults and historical revisions. Existing plans remain published.
   If duplicate defaults or revisions prevent index creation, reconcile the
   conflicting records from a backup before retrying. No history is automatically
   renumbered. Old geometry remains readable, but validation may require edits
   before saving or restoring a legacy plan.
4. Verify readiness, fetch the default and pinned plans, then check Consumers.
   A matching ETag confirms that a client reported the current version on its
   last request. It does not prove that the application is currently online.
   Roll back the application and restore its pre-upgrade backup together.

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
| `GET` | `/api/v1/plans/{plan_id}/history/{revision}` | Reader | Published geometry at that revision |
| `GET/PUT/DELETE` | `/api/v1/plans/{plan_id}/draft` | Admin | Fetch, save or discard the shared draft |
| `POST` | `/api/v1/plans/{plan_id}/publish` | Admin | Atomically publish the matching draft |
| `POST` | `/api/v1/validate` | Admin | Validate and normalize a v1 document without saving |
| `GET` | `/api/v1/consumers` | Admin | Most recent authenticated consumer checks |
| `GET` | `/api/v1/events` | Reader | Server-sent events containing published ID, revision and ETag tuples |
| `GET` | `/health/live`, `/health/ready` | Public | Liveness and SQLite readiness probes |

For create-only PUT use `If-None-Match: *`. Use `If-Match` with the current
published ETag on writes. Legacy direct writes remain unconditional without it.
Draft creation requires the published ETag. Subsequent draft writes, discard
and publish require the draft ETag returned in the response JSON. A 412
indicates a conflict. Drafts have no separate revision history.

Clients may subscribe to the event stream and revalidate changed plans.
The existing clients continue polling. Their bearer requests identify themselves
using `X-Siteplan-Consumer` with `cq_homenet`, `chains-automation` or `cq_storage`.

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
- Zone paths use pure dotted segments compatible with `chains-automation` ADR 0004 (e.g. `["House", "1st", "livingroom", "media_bench"]`).

### 3. Frontend: Shared Base Renderer & Composable Overlay Engine

Build the versioned ESM package with TypeScript declarations from the repository root after installing the web dependencies.

```sh
(cd web/src/siteplan && npm pack --pack-destination /tmp)
uv run python scripts/contract.py
../cq_homenet/.venv/bin/python scripts/contract.py --homenet
```

The package exposes `@cq/siteplan/schema`, `@cq/siteplan/geometry`,
`@cq/siteplan/overlays` and `@cq/siteplan/svg`. Install the tarball in a
consumer to adopt the package. Existing consumers use vendored modules.
Review their local differences before replacing files. The legacy sync script
overwrites files, including consumer-specific changes.

The JSON Schema in `contracts/` describes the wire types. Additional geometry
and reference checks run in the validators. Regenerate the schema with
`uv run python scripts/contract.py --write` when model changes are intentional.

Then render the architectural base map inside your own interactive `<svg>`, passing declarative, data-driven `overlays` derived from your app's placed items and layer checkboxes:

```ts
import { renderArchitecturalDefs, renderArchitecturalBaseSvg } from './siteplan/svg.ts';
import { getHeatmapLegend, type SitePlanOverlay } from './siteplan/overlays.ts';
import { clusterPlacedItems, localToSite, resolveOverlappingZones } from './siteplan/geometry.ts';

// 1. Put <defs> in your SVG (includes architectural patterns, shadows, and heat-blur filter):
const defsMarkup = renderArchitecturalDefs('myapp');

// 2. Build declarative overlays from your app's live placed items & layer toggles:
const overlays: SitePlanOverlay[] = [
  {
    kind: 'heatmap',
    id: 'temperature',
    palette: 'temperature',
    min: 16,
    max: 26,
    samples: sensors.map(s => ({ level_id: s.level_id, x_m: s.x_m, y_m: s.y_m, value: s.tempC })),
  },
  {
    kind: 'radius',
    id: 'ap-living',
    level_id: 'lvl:house-0',
    x_m: 4.5,
    y_m: 3.2,
    radius_m: 9,
    rings: [0.45, 0.78, 1.0],
    color: '#2b8a9b',
  },
  {
    kind: 'zone_badge',
    id: 'presence-living',
    zone_id: 'z-h0-living',
    icon: 'person',
    label: 'Motion',
    color: '#dc2626',
    pulse: true,
  },
  {
    kind: 'link',
    id: 'uplink-1',
    from: { level_id: 'lvl:house-0', x_m: 10.4, y_m: 5.0, label: 'Core' },
    to: { level_id: 'lvl:house-1', x_m: 9.0, y_m: 2.0, label: 'Office SW' },
    color: '#1f5f8b',
    label: '2.5G',
  },
];

// 3. Render in deterministic architectural Z-order:
//    footprint -> zone fills -> clipped heatmaps & radii -> fixtures & walls -> room labels -> links/badges/effects
const baseMarkup = renderArchitecturalBaseSvg(plan, {
  defsPrefix: 'myapp',
  scope: 'overview',        // 'overview' or a building.id
  ordinal: 0,               // 0 = 1st floor, 1 = 2nd floor, -1 = Basement
  levelId: null,            // set when viewing a single building level
  showDimensions: true,
  showZones: true,
  showOnionSkin: false,
  overlays,
});
```

#### Available Overlay Primitives (`siteplan/overlays.ts`)

| Kind | Z-Order Slot | Use Cases |
| --- | --- | --- |
| `zone_tint` | Zone fill layer | Room status tinting, density shading |
| `heatmap` | Under walls (clipped to floor footprint) | Smooth IDW temperature / humidity / signal / density fields |
| `radius` | Under walls (optional footprint clip) | Wi-Fi AP coverage rings, active light glows, directional camera/PIR FOV cones (`fov_deg` + `heading_deg`) |
| `link` | Above walls, below pins (view-space projected) | Network cables & uplinks (with automatic cross-floor `↑ 2nd floor` stubs), automation links |
| `zone_badge` | Above walls, below pins | Room-centered icon badges (`person`, `motion`, `temp`, `humidity`, `wifi`, `box`, `light`, `camera`, `lock`, `alert`) with optional `pulse` |
| `point_effect` | Above walls, below pins | Animated `pulse_ring` ripples, glows, or secondary glyphs at a placed item's `(x_m, y_m)` |

All overlay SVG output uses pure SVG presentation attributes and CSS classes (`.sp-pulse`) with zero inline HTML `style="..."` attributes so strict CSP policies (`default-src 'self'`) remain satisfied. Add a lightweight `@keyframes sp-pulse` rule in your app stylesheet to animate pulsing badges and ripples.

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

# Run locally (explicit local mode with both tokens unset)
SITEPLAN_DEVELOPMENT=1 SITEPLAN_INSECURE_COOKIE=1 uv run uvicorn siteplan_app.api:app --reload --port 8080
```

## Docker Build

```sh
docker build -t registry.k8s.int.kotelett.no/siteplan:latest .
docker push registry.k8s.int.kotelett.no/siteplan:latest
```

## Measurements for applications

Import `routeLengthM`, `openingContext` and `zoneVolumes` from
`@cq/siteplan/spatial`. Route length sums supplied cable segments in site
coordinates including level elevations and offsets. Supply bends and risers
explicitly. Opening context samples both sides of each opening and preserves
overlapping zones. Window bearings require an identifiable exterior edge and
assume clockwise north from the top of the site drawing. Materials are optional
wall metadata. Consumers own their physical models and device-specific values.

In Studio, use Arrange fixtures to offset, duplicate, align or distribute a
selection on one level. Print to scale opens the browser print dialog. Choose
actual size and a sheet large enough for the requested scale. Select Save as PDF
for a file.
