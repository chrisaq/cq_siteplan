<script lang="ts">
  import { onMount, untrack } from 'svelte';
  import type {
    Building, Fixture, FixtureKind, Level, Opening, Point2D, SitePlan, Wall, Zone, ZoneKind,
  } from '../../siteplan/schema.ts';
  import {
    effectiveLevelFootprint, FIXTURE_GROUPS, FLOOR_OPTIONS, floorLabel, floorSlugSuffix, getFixturePreset, resolveZonePaths, slugifySegment, validateSitePlan,
  } from '../../siteplan/schema.ts';
  import {
    buildingBounds, distanceM, formatLengthM, localToSite, polygonAreaM2, polygonCentroid,
    projectPointOnWall, resizeWallToLength, roundM, siteToLocal, snapPoint,
  } from '../../siteplan/geometry.ts';
  import {
    decomposeWall, polygonPointsAttr, renderFixtureSvg, renderLevelGeometrySvg, wallColor, ZONE_STYLES,
  } from '../../siteplan/svg.ts';

  import FixtureGroup from './FixtureGroup.svelte';
  import {History} from './history.ts';
  import {copyStory, parallelWall, closedRooms} from './operations.ts';

  let copyCurrent = $state(false);
  let offsetM = $state(1);
  function detectRooms() {
    const signature = (ring:Point2D[]) => ring.map(p => p.join(',')).sort().join('|');
    const existing = new Set(levelZones.map(z => signature(z.polygon)));
    const rooms = closedRooms(levelWalls).filter(r => !existing.has(signature(r)));
    if (!rooms.length) { saveError = 'No new closed rooms. Join wall endpoints at every corner and junction.'; return; }
    if (!window.confirm(`Create ${rooms.length} room zones on this floor?`)) return;
    pushUndo();
    const used = new Set(levelZones.map(z => z.slug));
    let i = 1;
    for (const polygon of rooms) {
      while (used.has('room_' + i)) i++;
      draft.zones.push({id:uid('z'),level_id:activeLevelId,slug:'room_'+i,name:'Room '+i++,parent_id:null,kind:'custom',polygon});
    }
    saveError = '';
  }

  type Tool = 'select' | 'wall' | 'door' | 'window' | 'passage' | 'zone_rect' | 'zone_poly' | 'fixture' | 'measure' | 'calibrate';
  type Selection =
    | { type: 'wall'; id: string }
    | { type: 'zone'; id: string }
    | { type: 'fixture'; id: string }
    | { type: 'building'; id: string }
    | { type: 'level_footprint'; id: string }
    | null;

  const ZONE_KINDS: ZoneKind[] = [
    'living', 'bedroom', 'kitchen', 'bath', 'utility', 'office', 'garage', 'hallway', 'storage',
    'furniture', 'rack', 'lawn', 'garden', 'patio', 'driveway', 'deck', 'outdoor', 'custom',
  ];
  const SWINGS: Opening['swing'][] = ['in-left', 'in-right', 'out-left', 'out-right', 'sliding', 'none'];

  let {
    initialPlan,
    initialLevelId = null,
    propertyId,
    onSave,
    onDeletePlan,
    onCancel,
  }: {
    initialPlan: SitePlan;
    initialLevelId?: string | null;
    propertyId: string;
    onSave: (plan: SitePlan, publish: boolean) => Promise<void>;
    onDeletePlan?: () => void;
    onCancel: () => void;
  } = $props();

  let draft = $state<SitePlan>(untrack(() => structuredClone($state.snapshot(initialPlan))));
  let activeLevelId = $state<string>(untrack(() => (
    initialLevelId && initialPlan.levels.some(l => l.id === initialLevelId)
      ? initialLevelId
      : (initialPlan.levels[0]?.id ?? 'lvl:site')
  )));

  let tool = $state<Tool>('select');
  let fixtureKind = $state<FixtureKind>('rack');
  let wallKind = $state<Wall['kind']>('interior');
  let gridM = $state<number>(0.25);
  let ortho = $state<boolean>(true);
  let selection = $state<Selection>(null);

  // Undo / Redo stacks
  const edits = new History();
  let canUndo = $state(false);
  let canRedo = $state(false);
  let dirty = $state(false);
  let saving = $state(false);
  let saveError = $state('');
  let savedFlash = $state(false);
  let savedFlashTimer: ReturnType<typeof setTimeout> | null = null;

  // Editor layer visibility toggles
  let showZones = $state(true);
  let showFixtures = $state(true);
  let showDimensions = $state(true);
  let showOnionSkin = $state(false);

  // Drawing transient state
  let wallStart = $state<Point2D | null>(null);
  let rectStart = $state<Point2D | null>(null);
  let polyPoints = $state<Point2D[]>([]);
  let measurePoints = $state<Point2D[]>([]);
  let cursorM = $state<Point2D | null>(null);
  let hoveredWallId = $state<string | null>(null);
  let hoveredOpeningPos = $state<{ wallId: string; offsetM: number; pt: Point2D } | null>(null);

  // Active drag state (tracks whether undo has been pushed on first real move)
  let dragState = $state<
    | { kind: 'pan'; startClient: Point2D; startView: { x: number; y: number } }
    | { kind: 'fixture'; id: string; offsetX: number; offsetY: number; moved: boolean }
    | { kind: 'wall_end'; id: string; end: 'a' | 'b'; moved: boolean }
    | { kind: 'wall_body'; id: string; startWorld: Point2D; origA: Point2D; origB: Point2D; moved: boolean }
    | { kind: 'zone_vertex'; id: string; index: number; moved: boolean }
    | { kind: 'zone_body'; id: string; startWorld: Point2D; origPoly: Point2D[]; moved: boolean }
    | { kind: 'building_body'; id: string; offsetX: number; offsetY: number; moved: boolean }
    | { kind: 'building_vertex'; id: string; index: number; inLocalFrame: boolean; moved: boolean }
    | { kind: 'level_vertex'; id: string; index: number; moved: boolean }
    | null
  >(null);

  // Blueprint trace image (client-side only)
  let blueprintUrl = $state<string | null>(null);
  let blueprintRotation = $state(0);
  let traceLocked = $state(false);
  const traceKey = $derived('siteplan.trace.v1.' + propertyId + '.' + activeLevelId);
  $effect(() => {
    const key = traceKey;
    calPoints = [];
    blueprintUrl = null;
    traceLocked = false;
    blueprintRotation = 0;
    try {
      const raw = localStorage.getItem(key);
      if (!raw) return;
      const trace = JSON.parse(raw);
      blueprintUrl = trace.url;
      blueprintOpacity = trace.opacity;
      blueprintScale = trace.scale;
      blueprintRotation = trace.rotation;
      blueprintOffset = trace.offset;
      blueprintNatSize = trace.size;
      traceLocked = true;
    } catch { saveError = 'Could not load the local tracing image.'; }
  });
  function saveTrace() {
    try {
      localStorage.setItem(traceKey, JSON.stringify({url:blueprintUrl, opacity:blueprintOpacity,
        scale:blueprintScale,rotation:blueprintRotation,offset:blueprintOffset,size:blueprintNatSize}));
      traceLocked = true;
    } catch { saveError = 'Browser storage full. Use a smaller image.'; }
  }
  let blueprintOpacity = $state(0.35);
  let blueprintScale = $state(1);
  let blueprintOffset = $state<Point2D>([0, 0]);
  let blueprintNatSize = $state<{ w: number; h: number }>({ w: 1000, h: 700 });
  let calPoints = $state<Point2D[]>([]);
  let calKnownMeters = $state('5.0');

  // Add building / Add story quick panels
  let showAddBuilding = $state(false);
  let newBuildingName = $state('Annex');
  let newBuildingW = $state(6);
  let newBuildingH = $state(5);

  let showAddLevel = $state(false);
  let newLevelBuildingId = $state<string>('');
  let newLevelOrdinal = $state(1);
  let newLevelName = $state('2nd Floor');
  let newLevelElevation = $state(2.7);
  let newLevelPrefix = $state('House.2nd');

  // Viewport (in meters)
  let svgEl: SVGSVGElement | undefined = $state();
  let view = $state({ x: -2, y: -2, w: 18, h: 13 });
  let canvasSize = $state({ w: 0, h: 0 });
  const RULER_PX = 24;

  const activeLevel = $derived(draft.levels.find(l => l.id === activeLevelId) ?? draft.levels[0]);
  const activeBuilding = $derived(
    activeLevel?.building_id ? draft.buildings.find(b => b.id === activeLevel.building_id) ?? null : null,
  );
  const belowLevel = $derived.by(() => {
    if (!activeLevel?.building_id) return null;
    return draft.levels
      .filter(l => l.building_id === activeLevel.building_id && l.ordinal < activeLevel.ordinal)
      .sort((a, b) => b.ordinal - a.ordinal)[0] ?? null;
  });
  const levelWalls = $derived(draft.walls.filter(w => w.level_id === activeLevelId));
  const levelZones = $derived(draft.zones.filter(z => z.level_id === activeLevelId));
  const levelFixtures = $derived(draft.fixtures.filter(f => f.level_id === activeLevelId));
  const resolvedPaths = $derived(resolveZonePaths(draft));
  const validationErrors = $derived(validateSitePlan(draft));

  const wallEndpoints = $derived.by(() => {
    const pts: Point2D[] = [];
    for (const w of levelWalls) {
      pts.push(w.a, w.b);
    }
    return pts;
  });

  const selectedWall = $derived(
    selection?.type === 'wall' ? draft.walls.find(w => w.id === selection!.id) ?? null : null,
  );
  const selectedZone = $derived(
    selection?.type === 'zone' ? draft.zones.find(z => z.id === selection!.id) ?? null : null,
  );
  const selectedFixture = $derived(
    selection?.type === 'fixture' ? draft.fixtures.find(f => f.id === selection!.id) ?? null : null,
  );
  const selectedBuilding = $derived(
    selection?.type === 'building' ? draft.buildings.find(b => b.id === selection!.id) ?? null : null,
  );
  const selectedLevelFootprint = $derived(
    selection?.type === 'level_footprint' ? draft.levels.find(l => l.id === selection!.id) ?? null : null,
  );

  // Check if newLevelBuildingId + newLevelOrdinal already exists
  const duplicateStoryWarning = $derived.by(() => {
    if (!showAddLevel) return '';
    if (!newLevelBuildingId) return draft.levels.some(l => !l.building_id) ? 'An outdoor level already exists.' : '';
    const existing = draft.levels.find(
      l => l.building_id === newLevelBuildingId && l.ordinal === Number(newLevelOrdinal),
    );
    return existing ? `This building already has a ${floorLabel(Number(newLevelOrdinal))} ("${existing.name}").` : '';
  });

  // Projection between SVG world meters and CSS canvas pixels (matches SVG preserveAspectRatio="xMidYMid meet")
  const canvasProjection = $derived.by(() => {
    const cw = canvasSize.w;
    const ch = canvasSize.h;
    if (cw <= 0 || ch <= 0) {
      return {
        ready: false,
        metersPerPx: 0.02,
        pxPerMeter: 50,
        padX: 0,
        padY: 0,
        visMinX: view.x,
        visMaxX: view.x + view.w,
        visMinY: view.y,
        visMaxY: view.y + view.h,
      };
    }
    const metersPerPx = Math.max(view.w / cw, view.h / ch);
    const pxPerMeter = 1 / metersPerPx;
    const padX = (cw - view.w * pxPerMeter) / 2;
    const padY = (ch - view.h * pxPerMeter) / 2;
    return {
      ready: true,
      metersPerPx,
      pxPerMeter,
      padX,
      padY,
      visMinX: view.x - padX * metersPerPx,
      visMaxX: view.x + (cw - padX) * metersPerPx,
      visMinY: view.y - padY * metersPerPx,
      visMaxY: view.y + (ch - padY) * metersPerPx,
    };
  });

  function worldToCanvasPx(wx: number, wy: number): Point2D {
    const p = canvasProjection;
    return [
      p.padX + (wx - view.x) * p.pxPerMeter,
      p.padY + (wy - view.y) * p.pxPerMeter,
    ];
  }

  // Live X/Y metric ruler ticks & cursor badges in crisp screen-pixel space
  const rulerGuide = $derived.by(() => {
    const p = canvasProjection;
    const candidates = [0.05, 0.1, 0.2, 0.25, 0.5, 1, 2, 5, 10, 20, 50];
    const step = candidates.find(s => s * p.pxPerMeter >= 55) ?? 50;
    const xTicks: { value: number; px: number; label: string }[] = [];
    const yTicks: { value: number; py: number; label: string }[] = [];
    if (p.ready) {
      const startX = Math.floor(p.visMinX / step) * step;
      const endX = Math.ceil(p.visMaxX / step) * step;
      for (let i = 0; i < 400; i++) {
        const x = Number((startX + i * step).toFixed(4));
        if (x > endX + 1e-6) break;
        const px = p.padX + (x - view.x) * p.pxPerMeter;
        if (px >= RULER_PX + 4 && px <= canvasSize.w - 4) {
          xTicks.push({ value: x, px, label: String(Number(x.toFixed(2))) });
        }
      }
      const startY = Math.floor(p.visMinY / step) * step;
      const endY = Math.ceil(p.visMaxY / step) * step;
      for (let i = 0; i < 400; i++) {
        const y = Number((startY + i * step).toFixed(4));
        if (y > endY + 1e-6) break;
        const py = p.padY + (y - view.y) * p.pxPerMeter;
        if (py >= RULER_PX + 4 && py <= canvasSize.h - 4) {
          yTicks.push({ value: y, py, label: String(Number(y.toFixed(2))) });
        }
      }
    }
    const cursorPx = cursorM && p.ready ? worldToCanvasPx(cursorM[0], cursorM[1]) : null;
    return { step, xTicks, yTicks, cursorPx };
  });

  function uid(prefix: string): string {
    const bytes = crypto.getRandomValues(new Uint32Array(3));
    return prefix + '_' + Array.from(bytes, n => n.toString(16).padStart(8,'0')).join('');
  }

  function pushUndo() {
    edits.begin($state.snapshot(draft));
    canUndo = true;
    canRedo = false;
    dirty = true;
    savedFlash = false;
  }

  function stepHistory(forward: boolean) {
    const next = edits.step($state.snapshot(draft),forward);
    if (!next) return;
    canUndo = edits.canUndo;
    canRedo = edits.canRedo;
    draft = next;
    if (!draft.levels.some(l => l.id === activeLevelId)) activeLevelId = draft.levels[0]?.id ?? activeLevelId;
    selection = null;
    dirty = true;
    savedFlash = false;
  }

  const undo = () => stepHistory(false);
  const redo = () => stepHistory(true);

  function fitLevel() {
    if (activeBuilding) {
      const b = buildingBounds(activeBuilding);
      view = { x: b.minX - 1.5, y: b.minY - 1.5, w: Math.max(8, b.width + 3), h: Math.max(6, b.height + 3) };
    } else {
      view = { x: -1.5, y: -1.5, w: draft.site.width_m + 3, h: draft.site.height_m + 3 };
    }
  }

  $effect(() => {
    void activeLevelId;
    wallStart = null;
    rectStart = null;
    polyPoints = [];
    selection = null;
    untrack(fitLevel);
  });

  // Suggest smart defaults for + Story whenever building or floor ordinal changes
  function suggestStoryDefaults(buildingId: string, preferredOrdinal?: number) {
    const bld = buildingId ? draft.buildings.find(b => b.id === buildingId) : null;
    const existingOrdinals = new Set(
      draft.levels.filter(l => (l.building_id ?? '') === buildingId).map(l => l.ordinal),
    );
    let ord = preferredOrdinal;
    if (ord === undefined) {
      // Pick next unused floor starting from 0 (1st floor) upwards
      ord = 0;
      while (existingOrdinals.has(ord) && ord < 10) ord += 1;
    }
    newLevelOrdinal = ord;
    const lbl = floorLabel(ord);
    const titleLbl = lbl.replace(/^./, c => c.toUpperCase());
    newLevelName = bld ? `${bld.name} — ${titleLbl}` : titleLbl;
    newLevelElevation = roundM(ord * 2.7, 0.1);
    const bSlug = bld ? slugifySegment(bld.name) : 'Outdoor';
    newLevelPrefix = `${bSlug}.${floorSlugSuffix(ord)}`;
  }

  function openAddLevel() {
    showAddBuilding = false;
    showAddLevel = !showAddLevel;
    if (showAddLevel) {
      copyCurrent = false;
      const bId = activeBuilding?.id ?? draft.buildings[0]?.id ?? '';
      newLevelBuildingId = bId;
      suggestStoryDefaults(bId);
    }
  }

  function clientToWorld(clientX: number, clientY: number): Point2D {
    if (!svgEl) return [0, 0];
    const rect = svgEl.getBoundingClientRect();
    const scaleX = view.w / rect.width;
    const scaleY = view.h / rect.height;
    const scale = Math.max(scaleX, scaleY);
    const renderedW = view.w / scale;
    const renderedH = view.h / scale;
    const padX = (rect.width - renderedW) / 2;
    const padY = (rect.height - renderedH) / 2;
    return [
      view.x + (clientX - rect.left - padX) * scale,
      view.y + (clientY - rect.top - padY) * scale,
    ];
  }

  function snappedWorld(raw: Point2D, anchor: Point2D | null = null, excludeWallId?: string): Point2D {
    const eps = excludeWallId
      ? levelWalls.filter(w => w.id !== excludeWallId).flatMap(w => [w.a, w.b])
      : wallEndpoints;
    return snapPoint(raw, {
      gridM,
      endpoints: eps,
      endpointRadiusM: gridM > 0 ? Math.min(0.25, gridM * 0.8) : Math.min(0.1, view.w * 0.006),
      anchor,
      ortho,
    });
  }

  function handleWheel(event: WheelEvent) {
    event.preventDefault();
    const factor = event.deltaY > 0 ? 1.14 : 0.88;
    const [mx, my] = clientToWorld(event.clientX, event.clientY);
    const nextW = Math.max(0.5, Math.min(120, view.w * factor));
    const nextH = Math.max(0.4, Math.min(90, view.h * factor));
    const rx = (mx - view.x) / view.w;
    const ry = (my - view.y) / view.h;
    view = { x: mx - rx * nextW, y: my - ry * nextH, w: nextW, h: nextH };
  }

  function handlePointerDown(event: PointerEvent) {
    if (event.button === 1 || (event.button === 0 && event.altKey)) {
      dragState = { kind: 'pan', startClient: [event.clientX, event.clientY], startView: { x: view.x, y: view.y } };
      (event.currentTarget as Element).setPointerCapture(event.pointerId);
      return;
    }
    if (event.button === 2) {
      wallStart = null;
      rectStart = null;
      polyPoints = [];
      measurePoints = [];
      return;
    }
    if (event.button !== 0) return;

    const raw = clientToWorld(event.clientX, event.clientY);

    if (tool === 'calibrate') {
      if (traceLocked) return;
      calPoints = [...calPoints.slice(-1), raw];
      return;
    }

    if (tool === 'measure') {
      const pt = snappedWorld(raw, measurePoints.length === 1 ? measurePoints[0] : null);
      if (measurePoints.length === 1) {
        measurePoints = [measurePoints[0], pt];
      } else {
        measurePoints = [pt];
      }
      return;
    }

    if (tool === 'wall') {
      const pt = snappedWorld(raw, wallStart);
      if (!wallStart) {
        wallStart = pt;
      } else if (distanceM(wallStart, pt) >= 0.01) {
        pushUndo();
        const wall: Wall = {
          id: uid('w'),
          level_id: activeLevelId,
          a: wallStart,
          b: pt,
          thickness_m: wallKind === 'exterior' ? 0.24 : wallKind === 'fence' ? 0.08 : 0.14,
          kind: wallKind,
          openings: [],
        };
        draft.walls = [...draft.walls, wall];
        selection = { type: 'wall', id: wall.id };
        wallStart = pt;
      }
      return;
    }

    if (tool === 'door' || tool === 'window' || tool === 'passage') {
      if (hoveredOpeningPos) {
        const wall = draft.walls.find(w => w.id === hoveredOpeningPos!.wallId);
        if (wall) {
          addOpeningToWall(wall, tool, hoveredOpeningPos.offsetM);
        }
      }
      return;
    }

    if (tool === 'zone_rect') {
      const pt = snappedWorld(raw);
      if (!rectStart) {
        rectStart = pt;
      } else {
        const x1 = Math.min(rectStart[0], pt[0]);
        const y1 = Math.min(rectStart[1], pt[1]);
        const x2 = Math.max(rectStart[0], pt[0]);
        const y2 = Math.max(rectStart[1], pt[1]);
        if (x2 - x1 >= 0.01 && y2 - y1 >= 0.01) {
          createZone([[x1, y1], [x2, y1], [x2, y2], [x1, y2]]);
        }
        rectStart = null;
      }
      return;
    }

    if (tool === 'zone_poly') {
      const pt = snappedWorld(raw, polyPoints.at(-1) ?? null);
      const closeRadius = Math.max(0.02, Math.min(0.25, gridM > 0 ? gridM * 1.2 : view.w * 0.012));
      if (polyPoints.length >= 3 && distanceM(pt, polyPoints[0]) <= closeRadius) {
        createZone(polyPoints);
        polyPoints = [];
      } else {
        polyPoints = [...polyPoints, pt];
      }
      return;
    }

    if (tool === 'fixture') {
      const pt = snappedWorld(raw);
      pushUndo();
      const preset = getFixturePreset(fixtureKind);
      const w = preset.defaultW;
      const h = preset.defaultH;
      const fix: Fixture = {
        id: uid('fix'),
        level_id: activeLevelId,
        kind: fixtureKind,
        label: fixtureKind === 'tree' || fixtureKind === 'toilet' || fixtureKind === 'pillar' ? '' : preset.label.split(' / ')[0],
        x_m: roundM(pt[0] - w / 2, 0.01),
        y_m: roundM(pt[1] - h / 2, 0.01),
        width_m: w,
        height_m: h,
        rotation_deg: 0,
        connects_level_id: null,
      };
      draft.fixtures = [...draft.fixtures, fix];
      selection = { type: 'fixture', id: fix.id };
      return;
    }

    if (tool === 'select') {
      // Only reached when clicking empty canvas background (all selectable elements stopPropagation)
      selection = null;
      dragState = { kind: 'pan', startClient: [event.clientX, event.clientY], startView: { x: view.x, y: view.y } };
      (event.currentTarget as Element).setPointerCapture(event.pointerId);
    }
  }

  function addOpeningToWall(wall: Wall, kind: Opening['kind'], centerOffsetM?: number) {
    const len = distanceM(wall.a, wall.b);
    const defaultWidth = kind === 'door' ? 0.9 : kind === 'window' ? 1.4 : 1.2;
    const width = roundM(Math.min(defaultWidth, Math.max(0.01, len - 0.02)), 0.01);
    if (width < 0.01 || len < 0.02) return;
    const targetCenter = centerOffsetM ?? len / 2;
    const offset = roundM(Math.max(0, Math.min(len - width, targetCenter - width / 2)), 0.01);
    if (offset + width > len + 1e-3) return;
    if (wall.openings.some(o => o.offset_m < offset + width - 0.001 && o.offset_m + o.width_m > offset + 0.001)) {
      saveError = 'This opening overlaps another. Use the canvas to choose a different position.';
      return;
    }
    saveError = '';
    pushUndo();
    const op: Opening = {
      id: uid('op'),
      kind,
      offset_m: offset,
      width_m: width,
      swing: kind === 'door' ? 'in-left' : 'none',
    };
    wall.openings = [...wall.openings, op];
    draft.walls = [...draft.walls];
    selection = { type: 'wall', id: wall.id };
  }

  function createZone(polygon: Point2D[]) {
    const center = polygonCentroid(polygon);
    const containing = levelZones
      .filter(z => {
        const [px, py] = center;
        let inside = false;
        for (let i = 0, j = z.polygon.length - 1; i < z.polygon.length; j = i++) {
          const [xi, yi] = z.polygon[i];
          const [xj, yj] = z.polygon[j];
          if (((yi > py) !== (yj > py)) && (px < ((xj - xi) * (py - yi)) / (yj - yi) + xi)) inside = !inside;
        }
        return inside;
      })
      .sort((a, b) => polygonAreaM2(a.polygon) - polygonAreaM2(b.polygon));

    const parentId = containing[0]?.id ?? null;
    const baseNum = levelZones.length + 1;
    const name = parentId ? `Subzone ${baseNum}` : `Zone ${baseNum}`;
    let slug = slugifySegment(name);
    const existingSlugs = new Set(
      levelZones.filter(z => z.parent_id === parentId).map(z => z.slug),
    );
    let suffix = 2;
    while (existingSlugs.has(slug)) {
      slug = `${slugifySegment(name)}_${suffix++}`;
    }

    pushUndo();
    const zone: Zone = {
      id: uid('z'),
      level_id: activeLevelId,
      parent_id: parentId,
      slug,
      name,
      kind: activeLevel?.building_id ? (parentId ? 'furniture' : 'living') : 'garden',
      polygon,
      color: null,
    };
    draft.zones = [...draft.zones, zone];
    selection = { type: 'zone', id: zone.id };
  }

  function handlePointerMove(event: PointerEvent) {
    const raw = clientToWorld(event.clientX, event.clientY);
    const anchor = tool === 'wall'
      ? wallStart
      : tool === 'zone_poly'
        ? (polyPoints.at(-1) ?? null)
        : (tool === 'measure' && measurePoints.length === 1 ? measurePoints[0] : null);
    cursorM = snappedWorld(raw, anchor);

    if (dragState) {
      const ds = dragState;
      if (ds.kind === 'pan' && svgEl) {
        const rect = svgEl.getBoundingClientRect();
        const scale = Math.max(view.w / rect.width, view.h / rect.height);
        const dx = (event.clientX - ds.startClient[0]) * scale;
        const dy = (event.clientY - ds.startClient[1]) * scale;
        view = { ...view, x: ds.startView.x - dx, y: ds.startView.y - dy };
      } else if (ds.kind === 'fixture') {
        const fix = draft.fixtures.find(f => f.id === ds.id);
        if (fix) {
          const snapped = snappedWorld([raw[0] - ds.offsetX, raw[1] - ds.offsetY]);
          const nx = roundM(snapped[0], 0.01);
          const ny = roundM(snapped[1], 0.01);
          if (nx !== fix.x_m || ny !== fix.y_m) {
            if (!ds.moved) { pushUndo(); ds.moved = true; }
            fix.x_m = nx;
            fix.y_m = ny;
            draft.fixtures = [...draft.fixtures];
          }
        }
      } else if (ds.kind === 'wall_end') {
        const wall = draft.walls.find(w => w.id === ds.id);
        if (wall) {
          const other = ds.end === 'a' ? wall.b : wall.a;
          const snapped = snappedWorld(raw, other, wall.id);
          if (distanceM(other, snapped) >= 0.01 && (snapped[0] !== wall[ds.end][0] || snapped[1] !== wall[ds.end][1])) {
            if (!ds.moved) { pushUndo(); ds.moved = true; }
            const linked = levelWalls.flatMap(w => (['a','b'] as const)
              .filter(end => distanceM(w[end], wall[ds.end]) < 0.0001).map(end => ({w,end})));
            for (const {w,end} of linked) {
              const len = distanceM(w[end === 'a' ? 'b' : 'a'], snapped);
              if (len < 0.01 || w.openings.some(op => op.offset_m + op.width_m > len + 0.001)) return;
            }
            for (const {w,end} of linked) w[end] = [...snapped];
            draft.walls = [...draft.walls];
          }
        }
      } else if (ds.kind === 'wall_body') {
        const wall = draft.walls.find(w => w.id === ds.id);
        if (wall) {
          const step = gridM > 0 ? gridM : 0.01;
          const dx = roundM(raw[0] - ds.startWorld[0], step);
          const dy = roundM(raw[1] - ds.startWorld[1], step);
          if (Math.abs(dx) > 1e-4 || Math.abs(dy) > 1e-4) {
            if (!ds.moved) { pushUndo(); ds.moved = true; }
            wall.a = [roundM(ds.origA[0] + dx, 0.01), roundM(ds.origA[1] + dy, 0.01)];
            wall.b = [roundM(ds.origB[0] + dx, 0.01), roundM(ds.origB[1] + dy, 0.01)];
            draft.walls = [...draft.walls];
          }
        }
      } else if (ds.kind === 'zone_vertex') {
        const zone = draft.zones.find(z => z.id === ds.id);
        if (zone && zone.polygon[ds.index]) {
          const snapped = snappedWorld(raw);
          const cur = zone.polygon[ds.index];
          if (snapped[0] !== cur[0] || snapped[1] !== cur[1]) {
            if (!ds.moved) { pushUndo(); ds.moved = true; }
            zone.polygon[ds.index] = snapped;
            zone.polygon = [...zone.polygon];
            draft.zones = [...draft.zones];
          }
        }
      } else if (ds.kind === 'zone_body') {
        const zone = draft.zones.find(z => z.id === ds.id);
        if (zone) {
          const step = gridM > 0 ? gridM : 0.01;
          const dx = roundM(raw[0] - ds.startWorld[0], step);
          const dy = roundM(raw[1] - ds.startWorld[1], step);
          if (Math.abs(dx) > 1e-4 || Math.abs(dy) > 1e-4) {
            if (!ds.moved) { pushUndo(); ds.moved = true; }
            zone.polygon = ds.origPoly.map(([x, y]) => [roundM(x + dx, 0.01), roundM(y + dy, 0.01)]);
            draft.zones = [...draft.zones];
          }
        }
      } else if (ds.kind === 'building_body') {
        const bld = draft.buildings.find(b => b.id === ds.id);
        if (bld) {
          const step = gridM > 0 ? gridM : 0.01;
          const nx = roundM(raw[0] - ds.offsetX, step);
          const ny = roundM(raw[1] - ds.offsetY, step);
          if (nx !== bld.origin_m[0] || ny !== bld.origin_m[1]) {
            if (!ds.moved) { pushUndo(); ds.moved = true; }
            bld.origin_m = [nx, ny];
            draft.buildings = [...draft.buildings];
          }
        }
      } else if (ds.kind === 'building_vertex') {
        const bld = draft.buildings.find(b => b.id === ds.id);
        if (bld && bld.footprint[ds.index]) {
          const localRaw = ds.inLocalFrame ? raw : siteToLocal(raw, bld);
          const snapped = snappedWorld(localRaw);
          const cur = bld.footprint[ds.index];
          if (snapped[0] !== cur[0] || snapped[1] !== cur[1]) {
            if (!ds.moved) { pushUndo(); ds.moved = true; }
            bld.footprint[ds.index] = snapped;
            bld.footprint = [...bld.footprint];
            draft.buildings = [...draft.buildings];
          }
        }
      } else if (ds.kind === 'level_vertex') {
        const lvl = draft.levels.find(l => l.id === ds.id);
        if (lvl?.footprint && lvl.footprint[ds.index]) {
          const snapped = snappedWorld(raw);
          const cur = lvl.footprint[ds.index];
          if (snapped[0] !== cur[0] || snapped[1] !== cur[1]) {
            if (!ds.moved) { pushUndo(); ds.moved = true; }
            lvl.footprint[ds.index] = snapped;
            lvl.footprint = [...lvl.footprint];
            draft.levels = [...draft.levels];
          }
        }
      }
      return;
    }

    // Hover wall projection for door / window / passage tools
    if (tool === 'door' || tool === 'window' || tool === 'passage') {
      let best: { wallId: string; offsetM: number; pt: Point2D; dist: number } | null = null;
      for (const wall of levelWalls) {
        const proj = projectPointOnWall(raw, wall);
        if (proj.distanceM <= 0.45 && (!best || proj.distanceM < best.dist)) {
          best = { wallId: wall.id, offsetM: proj.offsetM, pt: proj.projected, dist: proj.distanceM };
        }
      }
      hoveredWallId = best?.wallId ?? null;
      hoveredOpeningPos = best ? { wallId: best.wallId, offsetM: best.offsetM, pt: best.pt } : null;
    } else {
      hoveredWallId = null;
      hoveredOpeningPos = null;
    }
  }

  function handlePointerUp() {
    dragState = null;
  }

  function handleDblClick() {
    if (tool === 'zone_poly' && polyPoints.length >= 3) {
      createZone(polyPoints);
      polyPoints = [];
    }
  }

  function deleteSelected() {
    if (!selection) return;
    if (selection.type === 'building') {
      deleteBuilding(selection.id);
      return;
    }
    pushUndo();
    if (selection.type === 'wall') {
      draft.walls = draft.walls.filter(w => w.id !== selection!.id);
    } else if (selection.type === 'zone') {
      const id = selection.id;
      draft.zones = draft.zones
        .filter(z => z.id !== id)
        .map(z => z.parent_id === id ? { ...z, parent_id: null } : z);
    } else if (selection.type === 'fixture') {
      draft.fixtures = draft.fixtures.filter(f => f.id !== selection!.id);
    }
    selection = null;
  }

  function duplicateSelected() {
    if (!selection) return;
    const off = Math.max(0.2, gridM > 0 ? gridM : 0.2);
    if (selection.type === 'fixture' && selectedFixture) {
      pushUndo();
      const copy: Fixture = {
        ...structuredClone($state.snapshot(selectedFixture)),
        id: uid('fix'),
        x_m: roundM(selectedFixture.x_m + off, 0.01),
        y_m: roundM(selectedFixture.y_m + off, 0.01),
      };
      draft.fixtures = [...draft.fixtures, copy];
      selection = { type: 'fixture', id: copy.id };
    } else if (selection.type === 'wall' && selectedWall) {
      pushUndo();
      const copy: Wall = {
        ...structuredClone($state.snapshot(selectedWall)),
        id: uid('w'),
        a: [roundM(selectedWall.a[0] + off, 0.01), roundM(selectedWall.a[1] + off, 0.01)],
        b: [roundM(selectedWall.b[0] + off, 0.01), roundM(selectedWall.b[1] + off, 0.01)],
        openings: selectedWall.openings.map(op => ({ ...op, id: uid('op') })),
      };
      draft.walls = [...draft.walls, copy];
      selection = { type: 'wall', id: copy.id };
    } else if (selection.type === 'zone' && selectedZone) {
      pushUndo();
      const siblings = new Set(
        levelZones.filter(z => z.parent_id === selectedZone.parent_id).map(z => z.slug),
      );
      let slug = `${selectedZone.slug}_copy`;
      let idx = 2;
      while (siblings.has(slug)) slug = `${selectedZone.slug}_${idx++}`;
      const copy: Zone = {
        ...structuredClone($state.snapshot(selectedZone)),
        id: uid('z'),
        slug,
        name: `${selectedZone.name} (copy)`,
        polygon: selectedZone.polygon.map(([x, y]) => [roundM(x + off, 0.01), roundM(y + off, 0.01)]),
      };
      draft.zones = [...draft.zones, copy];
      selection = { type: 'zone', id: copy.id };
    }
  }

  function nudgeSelected(dx: number, dy: number) {
    if (!selection) return;
    if (selection.type === 'fixture' && selectedFixture) {
      pushUndo();
      selectedFixture.x_m = roundM(selectedFixture.x_m + dx, 0.01);
      selectedFixture.y_m = roundM(selectedFixture.y_m + dy, 0.01);
      draft.fixtures = [...draft.fixtures];
    } else if (selection.type === 'wall' && selectedWall) {
      pushUndo();
      selectedWall.a = [roundM(selectedWall.a[0] + dx, 0.01), roundM(selectedWall.a[1] + dy, 0.01)];
      selectedWall.b = [roundM(selectedWall.b[0] + dx, 0.01), roundM(selectedWall.b[1] + dy, 0.01)];
      draft.walls = [...draft.walls];
    } else if (selection.type === 'zone' && selectedZone) {
      pushUndo();
      selectedZone.polygon = selectedZone.polygon.map(([x, y]) => [roundM(x + dx, 0.01), roundM(y + dy, 0.01)]);
      draft.zones = [...draft.zones];
    } else if (selection.type === 'building' && selectedBuilding) {
      pushUndo();
      selectedBuilding.origin_m = [
        roundM(selectedBuilding.origin_m[0] + dx, 0.01),
        roundM(selectedBuilding.origin_m[1] + dy, 0.01),
      ];
      draft.buildings = [...draft.buildings];
    }
  }

  function rotateSelectedFixture(deltaDeg: number) {
    if (selection?.type !== 'fixture' || !selectedFixture) return;
    pushUndo();
    selectedFixture.rotation_deg = (((selectedFixture.rotation_deg + deltaDeg) % 360) + 360) % 360;
    draft.fixtures = [...draft.fixtures];
  }

  function splitWallAtMidpoint(wall: Wall) {
    const len = distanceM(wall.a, wall.b);
    if (len < 0.04) return;
    const half = len / 2;
    const mid: Point2D = [roundM((wall.a[0] + wall.b[0]) / 2, 0.01), roundM((wall.a[1] + wall.b[1]) / 2, 0.01)];
    if (wall.openings.some(op => op.offset_m < half - 0.001 && op.offset_m + op.width_m > half + 0.001)) {
      saveError = 'The midpoint crosses an opening. Move the opening before splitting.';
      return;
    }
    const firstOps = wall.openings.filter(op => op.offset_m + op.width_m <= half + 1e-3);
    const secondOps = wall.openings
      .filter(op => op.offset_m >= half - 1e-3)
      .map(op => ({ ...op, offset_m: roundM(Math.max(0, op.offset_m - half), 0.01) }));
    pushUndo();
    const w1: Wall = { ...wall, b: mid, openings: firstOps };
    const w2: Wall = {
      id: uid('w'),
      level_id: wall.level_id,
      a: mid,
      b: [...wall.b],
      thickness_m: wall.thickness_m,
      material: wall.material,
      kind: wall.kind,
      openings: secondOps,
    };
    draft.walls = draft.walls.flatMap(w => w.id === wall.id ? [w1, w2] : [w]);
    selection = { type: 'wall', id: w1.id };
  }

  export function snapshot() { return $state.snapshot(draft); }

  export function canLeave() {
    return !saving && (!dirty || window.confirm('Discard unsaved changes?'));
  }

  function handleExit() {
    if (dirty && !window.confirm('You have unsaved changes. Exit the editor and discard them?')) {
      return;
    }
    onCancel();
  }

  function deleteLevel(levelId: string) {
    if (draft.levels.length <= 1) return;
    pushUndo();
    draft.levels = draft.levels.filter(l => l.id !== levelId);
    draft.walls = draft.walls.filter(w => w.level_id !== levelId);
    draft.zones = draft.zones.filter(z => z.level_id !== levelId);
    draft.fixtures = draft.fixtures
      .filter(f => f.level_id !== levelId)
      .map(f => f.connects_level_id === levelId ? { ...f, connects_level_id: null } : f);
    if (activeLevelId === levelId) {
      activeLevelId = draft.levels[0]?.id ?? '';
    }
    selection = null;
  }

  function deleteBuilding(buildingId: string) {
    const bLevelIds = new Set(draft.levels.filter(l => l.building_id === buildingId).map(l => l.id));
    if (draft.levels.length - bLevelIds.size < 1) {
      // Ensure at least an outdoor level remains
      saveError = 'Keep at least one level in the plan (or use Delete plan to clear everything).';
      return;
    }
    pushUndo();
    draft.buildings = draft.buildings.filter(b => b.id !== buildingId);
    draft.levels = draft.levels.filter(l => !bLevelIds.has(l.id));
    draft.walls = draft.walls.filter(w => !bLevelIds.has(w.level_id));
    draft.zones = draft.zones.filter(z => !bLevelIds.has(z.level_id));
    draft.fixtures = draft.fixtures
      .filter(f => !bLevelIds.has(f.level_id))
      .map(f => (f.connects_level_id && bLevelIds.has(f.connects_level_id)) ? { ...f, connects_level_id: null } : f);
    if (bLevelIds.has(activeLevelId)) {
      activeLevelId = draft.levels[0]?.id ?? '';
    }
    selection = null;
  }

  function resizeBuildingFootprint(bld: Building, nextW: number, nextH: number) {
    if (!Number.isFinite(nextW) || !Number.isFinite(nextH) || nextW < 0.01 || nextH < 0.01) return;
    const oldBounds = buildingBounds(bld);
    if (oldBounds.width <= 0 || oldBounds.height <= 0) return;
    pushUndo();
    bld.footprint = [
      [oldBounds.minX, oldBounds.minY],
      [roundM(oldBounds.minX + nextW, 0.01), oldBounds.minY],
      [roundM(oldBounds.minX + nextW, 0.01), roundM(oldBounds.minY + nextH, 0.01)],
      [oldBounds.minX, roundM(oldBounds.minY + nextH, 0.01)],
    ];
    draft.buildings = [...draft.buildings];
  }

  function insertBuildingCorner(bld: Building, afterIndex: number, startDragInLocal?: boolean) {
    const a = bld.footprint[afterIndex];
    const b = bld.footprint[(afterIndex + 1) % bld.footprint.length];
    const mid: Point2D = [roundM((a[0] + b[0]) / 2, 0.01), roundM((a[1] + b[1]) / 2, 0.01)];
    pushUndo();
    bld.footprint = [
      ...bld.footprint.slice(0, afterIndex + 1),
      mid,
      ...bld.footprint.slice(afterIndex + 1),
    ];
    draft.buildings = [...draft.buildings];
    if (startDragInLocal !== undefined) {
      dragState = { kind: 'building_vertex', id: bld.id, index: afterIndex + 1, inLocalFrame: startDragInLocal, moved: true };
    }
  }

  function removeBuildingCorner(bld: Building, index: number) {
    if (bld.footprint.length <= 3) return;
    pushUndo();
    bld.footprint = bld.footprint.filter((_, i) => i !== index);
    draft.buildings = [...draft.buildings];
  }

  function insertZoneCorner(zone: Zone, afterIndex: number) {
    const a = zone.polygon[afterIndex];
    const b = zone.polygon[(afterIndex + 1) % zone.polygon.length];
    const mid: Point2D = [roundM((a[0] + b[0]) / 2, 0.01), roundM((a[1] + b[1]) / 2, 0.01)];
    pushUndo();
    zone.polygon = [
      ...zone.polygon.slice(0, afterIndex + 1),
      mid,
      ...zone.polygon.slice(afterIndex + 1),
    ];
    draft.zones = [...draft.zones];
    dragState = { kind: 'zone_vertex', id: zone.id, index: afterIndex + 1, moved: true };
  }

  function removeZoneCorner(zone: Zone, index: number) {
    if (zone.polygon.length <= 3) return;
    pushUndo();
    zone.polygon = zone.polygon.filter((_, i) => i !== index);
    draft.zones = [...draft.zones];
  }

  function syncExteriorWallsToFootprint(bld: Building, onlyActiveLevel: boolean) {
    const targetLevels = onlyActiveLevel && activeLevel?.building_id === bld.id
      ? [activeLevel]
      : draft.levels.filter(l => l.building_id === bld.id);
    if (!targetLevels.length || bld.footprint.length < 3) return;
    const targetIds = new Set(targetLevels.map(l => l.id));
    const unmatched = draft.walls.filter(w => targetIds.has(w.level_id) && w.kind === 'exterior');
    const kept = draft.walls.filter(w => !(targetIds.has(w.level_id) && w.kind === 'exterior'));
    const created: Wall[] = [];
    for (const lvl of targetLevels) {
      const fp = effectiveLevelFootprint(lvl, bld) ?? bld.footprint;
      for (let i = 0; i < fp.length; i++) {
        const a: Point2D = [fp[i][0], fp[i][1]];
        const b: Point2D = [fp[(i + 1) % fp.length][0], fp[(i + 1) % fp.length][1]];
        if (distanceM(a, b) < 0.01) continue;
        const match = unmatched.findIndex(w => w.level_id === lvl.id &&
          ((distanceM(w.a,a) < 0.001 && distanceM(w.b,b) < 0.001) ||
           (distanceM(w.b,a) < 0.001 && distanceM(w.a,b) < 0.001)));
        if (match >= 0) { created.push(...unmatched.splice(match, 1)); continue; }
        created.push({
          id: uid('w'),
          level_id: lvl.id,
          a,
          b,
          thickness_m: 0.24,
          kind: 'exterior',
          openings: [],
        });
      }
    }
    const count = unmatched.reduce((n,w) => n + w.openings.length, 0);
    if (count && !window.confirm(`Replacing these exterior walls removes ${count} openings. Continue?`)) return;
    pushUndo();
    draft.walls = [...kept, ...created];
  }

  function startCustomLevelFootprint(lvl: Level, bld: Building) {
    if (!lvl.footprint || lvl.footprint.length < 3) {
      pushUndo();
      lvl.footprint = bld.footprint.map(p => [...p]);
      draft.levels = [...draft.levels];
    }
    selection = { type: 'level_footprint', id: lvl.id };
  }

  function insertLevelCorner(lvl: Level, afterIndex: number, startDrag = false) {
    if (!lvl.footprint) return;
    const a = lvl.footprint[afterIndex];
    const b = lvl.footprint[(afterIndex + 1) % lvl.footprint.length];
    const mid: Point2D = [roundM((a[0] + b[0]) / 2, 0.01), roundM((a[1] + b[1]) / 2, 0.01)];
    pushUndo();
    lvl.footprint = [
      ...lvl.footprint.slice(0, afterIndex + 1),
      mid,
      ...lvl.footprint.slice(afterIndex + 1),
    ];
    draft.levels = [...draft.levels];
    if (startDrag) {
      dragState = { kind: 'level_vertex', id: lvl.id, index: afterIndex + 1, moved: true };
    }
  }

  function removeLevelCorner(lvl: Level, index: number) {
    if (!lvl.footprint || lvl.footprint.length <= 3) return;
    pushUndo();
    lvl.footprint = lvl.footprint.filter((_, i) => i !== index);
    draft.levels = [...draft.levels];
  }

  function polyBounds(poly: Point2D[]) {
    const xs = poly.map(p => p[0]);
    const ys = poly.map(p => p[1]);
    const minX = Math.min(...xs);
    const maxX = Math.max(...xs);
    const minY = Math.min(...ys);
    const maxY = Math.max(...ys);
    return { minX, minY, maxX, maxY, width: roundM(maxX - minX, 0.01), height: roundM(maxY - minY, 0.01) };
  }

  function setLevelFootprintRect(lvl: Level, minX: number, minY: number, width: number, height: number) {
    if (!Number.isFinite(width) || !Number.isFinite(height) || width < 0.01 || height < 0.01) return;
    pushUndo();
    lvl.footprint = [
      [roundM(minX, 0.01), roundM(minY, 0.01)],
      [roundM(minX + width, 0.01), roundM(minY, 0.01)],
      [roundM(minX + width, 0.01), roundM(minY + height, 0.01)],
      [roundM(minX, 0.01), roundM(minY + height, 0.01)],
    ];
    draft.levels = [...draft.levels];
  }

  function resetLevelFootprint(lvl: Level) {
    pushUndo();
    lvl.footprint = null;
    draft.levels = [...draft.levels];
    selection = null;
  }

  function updateWallLength(wall: Wall, rawVal: string) {
    const num = Number(rawVal);
    if (!Number.isFinite(num) || num < 0.01) return;
    const resized = resizeWallToLength(wall, num);
    if (resized.openings.length !== wall.openings.length) {
      saveError = 'Move or remove the affected openings before shortening this wall.';
      return;
    }
    pushUndo();
    draft.walls = draft.walls.map(w => w.id === wall.id ? resized : w);
  }

  function zoneBounds(zone: Zone) {
    const xs = zone.polygon.map(p => p[0]);
    const ys = zone.polygon.map(p => p[1]);
    const minX = Math.min(...xs);
    const maxX = Math.max(...xs);
    const minY = Math.min(...ys);
    const maxY = Math.max(...ys);
    return { minX, minY, maxX, maxY, width: roundM(maxX - minX, 0.01), height: roundM(maxY - minY, 0.01) };
  }

  function isAxisAlignedRect(poly: Point2D[]): boolean {
    if (poly.length !== 4) return false;
    const xs = new Set(poly.map(p => roundM(p[0], 0.01)));
    const ys = new Set(poly.map(p => roundM(p[1], 0.01)));
    return xs.size === 2 && ys.size === 2;
  }

  function resizeRectZone(zone: Zone, nextW: number, nextH: number) {
    if (!Number.isFinite(nextW) || !Number.isFinite(nextH) || nextW < 0.01 || nextH < 0.01) return;
    const b = zoneBounds(zone);
    pushUndo();
    zone.polygon = [
      [b.minX, b.minY],
      [roundM(b.minX + nextW, 0.01), b.minY],
      [roundM(b.minX + nextW, 0.01), roundM(b.minY + nextH, 0.01)],
      [b.minX, roundM(b.minY + nextH, 0.01)],
    ];
    draft.zones = [...draft.zones];
  }

  function splitLongestZoneEdge(zone: Zone) {
    if (zone.polygon.length < 3) return;
    let bestIdx = 0;
    let bestLen = -1;
    for (let i = 0; i < zone.polygon.length; i++) {
      const a = zone.polygon[i];
      const b = zone.polygon[(i + 1) % zone.polygon.length];
      const len = distanceM(a, b);
      if (len > bestLen) {
        bestLen = len;
        bestIdx = i;
      }
    }
    const a = zone.polygon[bestIdx];
    const b = zone.polygon[(bestIdx + 1) % zone.polygon.length];
    const mid: Point2D = [roundM((a[0] + b[0]) / 2, 0.01), roundM((a[1] + b[1]) / 2, 0.01)];
    pushUndo();
    zone.polygon = [
      ...zone.polygon.slice(0, bestIdx + 1),
      mid,
      ...zone.polygon.slice(bestIdx + 1),
    ];
    draft.zones = [...draft.zones];
  }

  function addBuilding() {
    const name = newBuildingName.trim() || 'Building';
    const w = Math.max(0.01, Number(newBuildingW) || 6);
    const h = Math.max(0.01, Number(newBuildingH) || 5);
    pushUndo();
    const bId = uid('bld');
    const lId = uid('lvl');
    const bld: Building = {
      id: bId,
      name,
      origin_m: [roundM(draft.site.width_m / 2 - w / 2, 0.01), roundM(draft.site.height_m / 2 - h / 2, 0.01)],
      rotation_deg: 0,
      footprint: [[0, 0], [w, 0], [w, h], [0, h]],
    };
    const lvl: Level = {
      id: lId,
      building_id: bId,
      name: `${name} — 1st Floor`,
      ordinal: 0,
      elevation_m: 0,
      ceiling_height_m: 2.4,
      path_prefix: [slugifySegment(name), floorSlugSuffix(0)],
    };
    const perimeter: Wall[] = [
      { id: uid('w'), level_id: lId, a: [0, 0], b: [w, 0], thickness_m: 0.24, kind: 'exterior', openings: [] },
      { id: uid('w'), level_id: lId, a: [w, 0], b: [w, h], thickness_m: 0.24, kind: 'exterior', openings: [] },
      { id: uid('w'), level_id: lId, a: [w, h], b: [0, h], thickness_m: 0.24, kind: 'exterior', openings: [] },
      { id: uid('w'), level_id: lId, a: [0, h], b: [0, 0], thickness_m: 0.24, kind: 'exterior', openings: [] },
    ];
    draft.buildings = [...draft.buildings, bld];
    draft.levels = [...draft.levels, lvl];
    draft.walls = [...draft.walls, ...perimeter];
    activeLevelId = lId;
    showAddBuilding = false;
  }

  function addLevel() {
    const name = newLevelName.trim() || floorLabel(Number(newLevelOrdinal) || 0);
    const bId = newLevelBuildingId || null;
    const prefix = newLevelPrefix
      .split('.')
      .map(s => slugifySegment(s))
      .filter(Boolean);
    pushUndo();
    const lId = uid('lvl');
    const lvl: Level = {
      id: lId,
      building_id: bId,
      name,
      ordinal: Number(newLevelOrdinal) || 0,
      elevation_m: Number(newLevelElevation) || 0,
      ceiling_height_m: bId ? 2.4 : null,
      path_prefix: prefix.length ? prefix : [slugifySegment(name)],
    };
    if (copyCurrent && activeLevel && bId && activeLevel.building_id === bId) {
      draft = copyStory($state.snapshot(draft), activeLevel.id, lvl, uid);
      activeLevelId = lId;
      showAddLevel = false;
      return;
    }
    draft.levels = [...draft.levels, lvl];
    const bld = bId ? draft.buildings.find(b => b.id === bId) : null;
    if (bld && bld.footprint.length >= 3) {
      const fp = bld.footprint;
      const extWalls: Wall[] = fp.map((pt, i) => ({
        id: uid('w'),
        level_id: lId,
        a: [...pt],
        b: [...fp[(i + 1) % fp.length]],
        thickness_m: 0.24,
        kind: 'exterior',
        openings: [],
      }));
      draft.walls = [...draft.walls, ...extWalls];
    }
    activeLevelId = lId;
    showAddLevel = false;
  }

  function handleBlueprintUpload(event: Event) {
    const input = event.currentTarget as HTMLInputElement;
    const file = input.files?.[0];
    if (!file) return;
    const key = traceKey;
    const reader = new FileReader();
    const img = new Image();
    img.onerror = () => { saveError = 'Invalid blueprint image.'; };
    img.onload = () => {
      if (key !== traceKey) return;
      traceLocked = false;
      blueprintRotation = 0;
      blueprintNatSize = { w: img.naturalWidth || 1000, h: img.naturalHeight || 700 };
      const targetW = activeBuilding ? buildingBounds(activeBuilding).width : draft.site.width_m;
      blueprintScale = targetW / blueprintNatSize.w;
      blueprintOffset = [0, 0];
      blueprintUrl = img.src;
    };
    reader.onload = () => { img.src = String(reader.result); };
    reader.readAsDataURL(file);
  }

  function applyCalibration() {
    if (calPoints.length < 2) return;
    const measured = distanceM(calPoints[0], calPoints[1]);
    const actual = Number(calKnownMeters);
    if (measured > 1e-4 && Number.isFinite(actual) && actual > 0) {
      blueprintScale = blueprintScale * (actual / measured);
      calPoints = [];
      tool = 'select';
    }
  }

  async function handleSave(publish = false) {
    saveError = '';
    if (validationErrors.length > 0) {
      saveError = validationErrors[0];
      return;
    }
    saving = true;
    try {
      const snapshot = $state.snapshot(draft);
      await onSave(snapshot, publish);
      dirty = JSON.stringify(snapshot) !== JSON.stringify(draft);
      savedFlash = !dirty;
      if (savedFlashTimer) clearTimeout(savedFlashTimer);
      savedFlashTimer = setTimeout(() => { savedFlash = false; }, 2800);
    } catch (err) {
      saveError = err instanceof Error ? err.message : 'Failed to save floor plan';
    } finally {
      saving = false;
    }
  }

  onMount(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 's') {
        e.preventDefault();
        if (!saving && validationErrors.length === 0) void handleSave();
        return;
      }
      const tag = (e.target as HTMLElement)?.tagName;
      if (tag === 'INPUT' || tag === 'SELECT' || tag === 'TEXTAREA') return;
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'z') {
        e.preventDefault();
        if (e.shiftKey) redo();
        else undo();
      } else if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'd') {
        if (selection) {
          e.preventDefault();
          duplicateSelected();
        }
      } else if (e.key.toLowerCase() === 'r' && !e.metaKey && !e.ctrlKey && !e.altKey) {
        if (selection?.type === 'fixture') {
          e.preventDefault();
          rotateSelectedFixture(e.shiftKey ? -90 : 90);
        }
      } else if (e.key === 'ArrowUp' || e.key === 'ArrowDown' || e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
        if (selection) {
          e.preventDefault();
          const base = gridM > 0 ? gridM : 0.01;
          const step = e.shiftKey ? Math.max(0.1, base * 10) : base;
          const dx = e.key === 'ArrowLeft' ? -step : e.key === 'ArrowRight' ? step : 0;
          const dy = e.key === 'ArrowUp' ? -step : e.key === 'ArrowDown' ? step : 0;
          nudgeSelected(dx, dy);
        }
      } else if (e.key === 'Escape') {
        wallStart = null;
        rectStart = null;
        polyPoints = [];
        measurePoints = [];
        if (tool !== 'select') tool = 'select';
        else selection = null;
      } else if (e.key === 'Delete' || e.key === 'Backspace') {
        if (selection) {
          e.preventDefault();
          deleteSelected();
        }
      }
    };
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      if (!dirty) return;
      e.preventDefault();
      e.returnValue = '';
    };
    window.addEventListener('keydown', onKey);
    window.addEventListener('beforeunload', onBeforeUnload);
    return () => {
      window.removeEventListener('keydown', onKey);
      window.removeEventListener('beforeunload', onBeforeUnload);
      if (savedFlashTimer) clearTimeout(savedFlashTimer);

    };
  });
</script>

<section class="fp-editor-shell card">
  <header class="fp-editor-topbar">
    <div class="fp-editor-top-left">
      <span class="tag status-warn">Edit mode</span>
      <select aria-label="Active level" bind:value={activeLevelId}>
        {#each draft.levels as lvl (lvl.id)}
          {@const bName = lvl.building_id ? draft.buildings.find(b => b.id === lvl.building_id)?.name : null}
          <option value={lvl.id}>
            {bName ? `${bName} · ` : ''}{lvl.name} ({lvl.building_id ? floorLabel(lvl.ordinal) : 'Outdoor'})
          </option>
        {/each}
      </select>
      <button type="button" class="light fp-btn-sm" onclick={() => { showAddBuilding = !showAddBuilding; showAddLevel = false; }}>+ Building</button>
      <button type="button" class="light fp-btn-sm" onclick={detectRooms}>Detect rooms</button>
      <button type="button" class="light fp-btn-sm" onclick={openAddLevel}>+ Story</button>
    </div>

    <div class="fp-editor-top-mid">
      <label class="fp-inline-ctl">
        Snap
        <select bind:value={gridM}>
          <option value={0.01}>1 cm</option>
          <option value={0.05}>5 cm</option>
          <option value={0.1}>10 cm</option>
          <option value={0.25}>25 cm</option>
          <option value={0.5}>50 cm</option>
          <option value={0}>Off</option>
        </select>
      </label>
      <label class="fp-inline-ctl">
        <input type="checkbox" bind:checked={ortho} /> Ortho 45°
      </label>
      <div class="fp-divider"></div>
      <label class="fp-inline-ctl" title="Show zones"><input type="checkbox" bind:checked={showZones} /> Zones</label>
      <label class="fp-inline-ctl" title="Show fixtures"><input type="checkbox" bind:checked={showFixtures} /> Fixtures</label>
      <label class="fp-inline-ctl" title="Show wall dimensions"><input type="checkbox" bind:checked={showDimensions} /> Dims</label>
      {#if belowLevel}
        <label class="fp-inline-ctl" title={`Ghost ${belowLevel.name} underneath for alignment`}><input type="checkbox" bind:checked={showOnionSkin} /> Below floor</label>
      {/if}
      <div class="fp-divider"></div>
      <button type="button" class="light fp-btn-sm" onclick={undo} disabled={!canUndo} title="Undo (Ctrl+Z)">↶ Undo</button>
      <button type="button" class="light fp-btn-sm" onclick={redo} disabled={!canRedo} title="Redo (Ctrl+Shift+Z)">↷ Redo</button>
      <button type="button" class="light fp-btn-sm" onclick={fitLevel}>Fit</button>
    </div>

    <div class="fp-editor-top-right">
      {#if savedFlash}
        <span class="tag status-ok">Saved</span>
      {:else if validationErrors.length > 0}
        <span class="tag status-error" title={validationErrors.join('\n')}>{validationErrors.length} issue{validationErrors.length === 1 ? '' : 's'}</span>
      {:else}
        <span class="tag status-ok">Valid plan</span>
      {/if}
      {#if onDeletePlan}
        <button type="button" class="danger fp-btn-sm" onclick={onDeletePlan} disabled={saving}>Delete plan</button>
      {/if}
      <button type="button" class="primary fp-btn-sm" onclick={() => handleSave(true)} disabled={saving || validationErrors.length > 0}>Publish</button>
      <button type="button" class="light fp-btn-sm" onclick={handleExit} disabled={saving}>Exit editor</button>
      <button type="button" class="primary fp-btn-sm" onclick={() => handleSave()} disabled={saving || validationErrors.length > 0} title="Save progress without exiting (Ctrl+S)">
        {saving ? 'Saving…' : dirty ? 'Save draft*' : 'Save draft'}
      </button>
    </div>
  </header>

  {#if saveError}
    <p class="error fp-banner-msg" role="alert">{saveError}</p>
  {/if}

  {#if showAddBuilding}
    <div class="fp-quick-popover">
      <strong>New building</strong>
      <label>Name <input type="text" bind:value={newBuildingName} /></label>
      <label>Width (m) <input type="number" step="0.01" min="0.01" bind:value={newBuildingW} /></label>
      <label>Depth (m) <input type="number" step="0.01" min="0.01" bind:value={newBuildingH} /></label>
      <button type="button" class="primary fp-btn-sm" onclick={addBuilding}>Create building</button>
      <button type="button" class="light fp-btn-sm" onclick={() => showAddBuilding = false}>Cancel</button>
    </div>
  {/if}

  {#if showAddLevel}
    <div class="fp-quick-popover">
      <div class="fp-quick-popover-row">
        <strong>New story / level</strong>
        {#if newLevelBuildingId && activeLevel?.building_id === newLevelBuildingId}
          <label><input type="checkbox" bind:checked={copyCurrent} /> Copy geometry from {activeLevel.name}</label>
        {/if}
        <label>Building
          <select value={newLevelBuildingId} onchange={e => { newLevelBuildingId = e.currentTarget.value; suggestStoryDefaults(newLevelBuildingId); }}>
            <option value="">Outdoor / Site</option>
            {#each draft.buildings as b (b.id)}<option value={b.id}>{b.name}</option>{/each}
          </select>
        </label>
        <label>Floor
          <select value={String(newLevelOrdinal)} onchange={e => suggestStoryDefaults(newLevelBuildingId, Number(e.currentTarget.value))}>
            {#each FLOOR_OPTIONS as opt (opt.ordinal)}
              <option value={String(opt.ordinal)}>{opt.label}</option>
            {/each}
          </select>
        </label>
        <label>Name <input type="text" bind:value={newLevelName} /></label>
        <label>Elevation (m) <input type="number" step="0.01" bind:value={newLevelElevation} /></label>
        <label>Path prefix <input type="text" class="mono" bind:value={newLevelPrefix} /></label>
        <button type="button" class="primary fp-btn-sm" onclick={addLevel} disabled={Boolean(duplicateStoryWarning)}>Create story</button>
        <button type="button" class="light fp-btn-sm" onclick={() => showAddLevel = false}>Cancel</button>
      </div>
      <div class="fp-quick-popover-help">
        <span class="muted">Norwegian floor numbering: <strong>1st floor</strong> = ground level, <strong>2nd floor</strong> = one floor up, <strong>Basement</strong> = below ground.</span>
        {#if duplicateStoryWarning}
          <span class="fp-validation-err">{duplicateStoryWarning}</span>
        {/if}
      </div>
    </div>
  {/if}

  <div class="fp-editor-workspace">
    <!-- Left Tool Palette -->
    <aside class="fp-tool-dock" aria-label="Drawing tools">
      <div class="fp-tool-group">
        <span class="fp-tool-heading">Tools</span>
        {#each [
          ['select', 'Select / Edit'],
          ['wall', 'Draw wall'],
          ['door', 'Add door'],
          ['window', 'Add window'],
          ['passage', 'Add passage'],
          ['zone_rect', 'Zone (Rect)'],
          ['zone_poly', 'Zone (Poly)'],
          ['fixture', 'Add fixture'],
          ['measure', 'Measure'],
        ] as [id, label]}
          <button
            type="button"
            class="fp-tool-btn"
            class:active={tool === id}
            onclick={() => { tool = id as Tool; wallStart = null; rectStart = null; polyPoints = []; measurePoints = []; }}
          >
            {label}
          </button>
        {/each}
      </div>

      {#if tool === 'select'}
        <p class="muted fp-tool-tip">Click elements to edit/drag. Shortcuts: Ctrl+S save, Ctrl+D duplicate, Arrows nudge, R rotate, Del delete.</p>
      {/if}

      {#if tool === 'measure'}
        <p class="muted fp-tool-tip">Click two points to measure distance, ΔX, and ΔY. Right-click or Esc clears.</p>
      {/if}

      {#if tool === 'wall'}
        <div class="fp-tool-group">
          <span class="fp-tool-heading">Wall type</span>
          <select bind:value={wallKind}>
            <option value="exterior">Exterior (24 cm)</option>
            <option value="interior">Interior (14 cm)</option>
            <option value="fence">Fence (8 cm)</option>
            <option value="retaining">Retaining</option>
          </select>
          <p class="muted fp-tool-tip">Click points to draw wall chain. Right-click or Esc stops.</p>
        </div>
      {/if}

      {#if tool === 'fixture'}
        <div class="fp-tool-group">
          <span class="fp-tool-heading">Fixture kind</span>
          <select bind:value={fixtureKind}>
            {#each FIXTURE_GROUPS as group (group.label)}
              <optgroup label={group.label}>
                {#each group.items as item (item.kind)}
                  <option value={item.kind}>{item.label}</option>
                {/each}
              </optgroup>
            {/each}
          </select>
          <p class="muted fp-tool-tip">Click on plan to place fixture. Press R to rotate 90°.</p>
        </div>
      {/if}

      <div class="fp-tool-group">
        <span class="fp-tool-heading">Blueprint trace</span>
        <label class="fp-upload-btn">
          Load image
          <input type="file" accept="image/*" disabled={traceLocked} onchange={handleBlueprintUpload} hidden />
        </label>
        {#if blueprintUrl}
          <label><input type="checkbox" bind:checked={traceLocked} /> Lock trace</label>
          <fieldset disabled={traceLocked}>
          <label>Rotation °<input type="number" bind:value={blueprintRotation} /></label>
          <label>X (m)<input type="number" step="0.01" bind:value={blueprintOffset[0]} /></label>
          <label>Y (m)<input type="number" step="0.01" bind:value={blueprintOffset[1]} /></label>
          <label class="fp-tool-tip">
            Opacity ({Math.round(blueprintOpacity * 100)}%)
            <input type="range" min="0.05" max="0.85" step="0.05" bind:value={blueprintOpacity} />
          </label>
          <button
            type="button"
            class="fp-tool-btn"
            class:active={tool === 'calibrate'}
            onclick={() => { tool = 'calibrate'; calPoints = []; }}
          >
            2-point scale
          </button>
          {#if tool === 'calibrate'}
            <p class="muted fp-tool-tip">Click 2 ends of a known wall ({calPoints.length}/2).</p>
            {#if calPoints.length === 2}
              <label class="fp-tool-tip">Known length (m)
                <input type="number" step="0.01" min="0.01" bind:value={calKnownMeters} />
              </label>
              <button type="button" class="primary fp-btn-sm" onclick={applyCalibration}>Apply scale</button>
            {/if}
          {/if}
          <button class="light fp-btn-sm" onclick={saveTrace}>Keep on this browser</button>
          <button type="button" class="text-button danger-link" onclick={() => { localStorage.removeItem(traceKey); blueprintUrl = null; calPoints = []; }}>Remove trace</button>
          </fieldset>
        {/if}
      </div>
    </aside>

    <!-- Center Metric Canvas -->
    <div class="fp-editor-canvas-wrap" bind:clientWidth={canvasSize.w} bind:clientHeight={canvasSize.h}>
      <!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
      <svg
        bind:this={svgEl}
        class="fp-svg fp-editor-svg"
        class:cursor-cross={tool !== 'select'}
        viewBox={`${view.x} ${view.y} ${view.w} ${view.h}`}
        onwheel={handleWheel}
        onpointerdown={handlePointerDown}
        onpointermove={handlePointerMove}
        onpointerup={handlePointerUp}
        ondblclick={handleDblClick}
        oncontextmenu={e => { e.preventDefault(); wallStart = null; rectStart = null; polyPoints = []; }}
        role="application"
        aria-label="Floor plan CAD editor canvas"
      >
        <defs>
          <pattern id="fp-ed-grid-sm" width="0.5" height="0.5" patternUnits="userSpaceOnUse">
            <path d="M 0.5 0 L 0 0 0 0.5" fill="none" stroke="#e4ecee" stroke-width="0.018" />
          </pattern>
          <pattern id="fp-ed-grid-lg" width="2" height="2" patternUnits="userSpaceOnUse">
            <rect width="2" height="2" fill="url(#fp-ed-grid-sm)" />
            <path d="M 2 0 L 0 0 0 2" fill="none" stroke="#cfdce0" stroke-width="0.032" />
          </pattern>
          <pattern id="fp-ed-roof-hatch" width="0.7" height="0.7" patternUnits="userSpaceOnUse" patternTransform="rotate(35)">
            <rect width="0.7" height="0.7" fill="#e9eff0" />
            <line x1="0" y1="0" x2="0" y2="0.7" stroke="#cfdadd" stroke-width="0.09" />
          </pattern>
        </defs>

        <!-- Background architectural paper & metric grid -->
        <rect x={view.x - 50} y={view.y - 50} width={view.w + 100} height={view.h + 100} fill="#fafaf6" />
        <rect x={-20} y={-20} width={draft.site.width_m + 60} height={draft.site.height_m + 60} fill="url(#fp-ed-grid-lg)" />

        <!-- Blueprint trace image overlay -->
        {#if blueprintUrl}
          <image
            href={blueprintUrl}
            transform={`rotate(${blueprintRotation} ${blueprintOffset[0]} ${blueprintOffset[1]})`}
            x={blueprintOffset[0]}
            y={blueprintOffset[1]}
            width={blueprintNatSize.w * blueprintScale}
            height={blueprintNatSize.h * blueprintScale}
            opacity={blueprintOpacity}
            pointer-events="none"
          />
        {/if}

        <!-- Site boundary or building/level footprint -->
        {#if activeBuilding}
          {@const curLvlFp = effectiveLevelFootprint(activeLevel, activeBuilding) ?? activeBuilding.footprint}
          {#if activeLevel?.footprint && activeLevel.footprint.length >= 3}
            <polygon
              points={polygonPointsAttr(activeBuilding.footprint)}
              fill="url(#fp-ed-roof-hatch)"
              fill-opacity="0.72"
              stroke="#97abb3"
              stroke-width="0.06"
              stroke-dasharray="0.22 0.14"
            />
          {/if}
          <polygon
            points={polygonPointsAttr(curLvlFp)}
            fill="#ffffff"
            stroke="#9fb4bc"
            stroke-width="0.06"
          />
        {:else}
          <rect
            x="0"
            y="0"
            width={draft.site.width_m}
            height={draft.site.height_m}
            fill="#f2f6ee"
            stroke="#9ab094"
            stroke-width="0.08"
            stroke-dasharray="0.3 0.2"
          />
        {/if}

        <!-- Ghosted floor below (onion-skin for aligning walls & stairs across stories) -->
        {#if showOnionSkin && belowLevel}
          {@html renderLevelGeometrySvg(draft, belowLevel, { ghost: true, showZones, showDimensions: false })}
        {/if}

        <!-- Zones (parents first, then nested/overlapping) -->
        {#if showZones}
          {#each [...levelZones.filter(z => !z.parent_id), ...levelZones.filter(z => Boolean(z.parent_id))] as zone (zone.id)}
          {@const st = ZONE_STYLES[zone.kind] ?? ZONE_STYLES.custom}
          {@const isSel = selection?.type === 'zone' && selection.id === zone.id}
          {@const c = polygonCentroid(zone.polygon)}
          <g
            class="fp-selectable"
            role="button"
            tabindex="0"
            aria-label={`Select zone ${zone.name}`}
            onpointerdown={e => {
              if (tool !== 'select' || e.button !== 0 || e.altKey) return;
              e.stopPropagation();
              selection = { type: 'zone', id: zone.id };
              const pt = clientToWorld(e.clientX, e.clientY);
              dragState = {
                kind: 'zone_body',
                id: zone.id,
                startWorld: pt,
                origPoly: zone.polygon.map(p => [...p]),
                moved: false,
              };
            }}
            onkeydown={e => { if (e.key === 'Enter' && tool === 'select') selection = { type: 'zone', id: zone.id }; }}
          >
            <polygon
              points={polygonPointsAttr(zone.polygon)}
              fill={zone.color || st.fill}
              fill-opacity={zone.kind === 'custom' ? 0.24 : zone.parent_id ? 0.58 : 0.86}
              stroke={isSel ? '#20635c' : st.stroke}
              stroke-width={isSel ? 0.1 : 0.045}
              stroke-dasharray={zone.parent_id || st.dash ? (st.dash ?? '0.14 0.1') : undefined}
            />
            <text x={c[0]} y={c[1]} text-anchor="middle" dominant-baseline="middle" font-size={zone.parent_id ? '0.26' : '0.35'} font-weight="600" fill={st.label} pointer-events="none">
              {zone.name}
            </text>
            <text x={c[0]} y={c[1] + 0.34} text-anchor="middle" font-size="0.21" fill={st.label} opacity="0.72" pointer-events="none">
              {polygonAreaM2(zone.polygon).toFixed(1)} m²
            </text>
          </g>
          {/each}
        {/if}

        <!-- Buildings on Outdoor level (rendered above outdoor lawn so clicking selects them cleanly) -->
        {#if !activeBuilding}
          {#each draft.buildings as bld (bld.id)}
            {@const c = polygonCentroid(bld.footprint)}
            {@const isSel = selection?.type === 'building' && selection.id === bld.id}
            <g
              transform={`translate(${bld.origin_m[0]}, ${bld.origin_m[1]}) rotate(${bld.rotation_deg})`}
              class="fp-selectable"
              role="button"
              tabindex="0"
              aria-label={`Select building ${bld.name}`}
              onpointerdown={e => {
                if (tool !== 'select' || e.button !== 0 || e.altKey) return;
                e.stopPropagation();
                selection = { type: 'building', id: bld.id };
                const pt = clientToWorld(e.clientX, e.clientY);
                dragState = {
                  kind: 'building_body',
                  id: bld.id,
                  offsetX: pt[0] - bld.origin_m[0],
                  offsetY: pt[1] - bld.origin_m[1],
                  moved: false,
                };
              }}
              onkeydown={e => { if (e.key === 'Enter' && tool === 'select') selection = { type: 'building', id: bld.id }; }}
            >
              <polygon
                points={polygonPointsAttr(bld.footprint)}
                fill="#ffffff"
                fill-opacity="0.92"
                stroke={isSel ? '#20635c' : '#536c75'}
                stroke-width={isSel ? '0.16' : '0.09'}
              />
              <text x={c[0]} y={c[1]} text-anchor="middle" dominant-baseline="middle" font-size="0.65" font-weight="700" fill="#274049" pointer-events="none">{bld.name}</text>
            </g>
          {/each}
        {/if}

        <!-- Fixtures -->
        {#if showFixtures}
          {#each levelFixtures as fix (fix.id)}
            {@const isSel = selection?.type === 'fixture' && selection.id === fix.id}
            <g
              class="fp-selectable"
              role="button"
              tabindex="0"
              aria-label={`Select fixture ${fix.label || fix.kind}`}
              onpointerdown={e => {
                if (tool !== 'select' || e.button !== 0 || e.altKey) return;
                e.stopPropagation();
                selection = { type: 'fixture', id: fix.id };
                const pt = clientToWorld(e.clientX, e.clientY);
                dragState = { kind: 'fixture', id: fix.id, offsetX: pt[0] - fix.x_m, offsetY: pt[1] - fix.y_m, moved: false };
              }}
            >
              {@html renderFixtureSvg(fix, false, isSel)}
            </g>
          {/each}
        {/if}

        <!-- Walls + Openings -->
        {#each levelWalls as wall (wall.id)}
          {@const geom = decomposeWall(wall)}
          {@const isSel = selection?.type === 'wall' && selection.id === wall.id}
          {@const isHover = hoveredWallId === wall.id}
          {@const stroke = isSel ? '#20635c' : isHover ? '#2a8795' : wallColor(wall.kind)}
          {@const len = distanceM(wall.a, wall.b)}
          <g
            class="fp-selectable"
            role="button"
            tabindex="0"
            aria-label={`Select wall ${wall.id}`}
            onpointerdown={e => {
              if (tool !== 'select' || e.button !== 0 || e.altKey) return;
              e.stopPropagation();
              selection = { type: 'wall', id: wall.id };
              const pt = clientToWorld(e.clientX, e.clientY);
              dragState = {
                kind: 'wall_body',
                id: wall.id,
                startWorld: pt,
                origA: [...wall.a],
                origB: [...wall.b],
                moved: false,
              };
            }}
            onkeydown={e => { if (e.key === 'Enter' && tool === 'select') selection = { type: 'wall', id: wall.id }; }}
          >
            <!-- Wide invisible hit target for easy selection -->
            <line x1={wall.a[0]} y1={wall.a[1]} x2={wall.b[0]} y2={wall.b[1]} stroke="transparent" stroke-width={Math.max(0.46, wall.thickness_m + 0.24)} />
            {#each geom.segments as seg}
              <line
                x1={seg.a[0]} y1={seg.a[1]} x2={seg.b[0]} y2={seg.b[1]}
                {stroke}
                stroke-width={wall.thickness_m}
                stroke-linecap="square"
                stroke-dasharray={wall.kind === 'fence' ? '0.24 0.14' : undefined}
              />
            {/each}
            {#each geom.openings as op (op.opening.id)}
              {#if op.opening.kind === 'window'}
                <line x1={op.p1[0]} y1={op.p1[1]} x2={op.p2[0]} y2={op.p2[1]} stroke="#ffffff" stroke-width={op.thickness * 0.92} />
                <line x1={op.p1[0]} y1={op.p1[1]} x2={op.p2[0]} y2={op.p2[1]} stroke="#5e96a8" stroke-width={Math.max(0.04, op.thickness * 0.26)} />
              {:else if op.opening.kind === 'door' && op.doorArcPath && op.doorLeafEnd}
                {@const hinge = op.opening.swing.endsWith('right') ? op.p2 : op.p1}
                <path d={op.doorArcPath} fill="none" stroke="#8aa0a8" stroke-width="0.035" stroke-dasharray="0.09 0.07" />
                <line x1={hinge[0]} y1={hinge[1]} x2={op.doorLeafEnd[0]} y2={op.doorLeafEnd[1]} stroke="#56493c" stroke-width="0.065" stroke-linecap="round" />
              {:else}
                <line x1={op.p1[0]} y1={op.p1[1]} x2={op.p2[0]} y2={op.p2[1]} stroke="#9cb0b6" stroke-width="0.05" stroke-dasharray="0.12 0.1" />
              {/if}
            {/each}
            {#if showDimensions && (len >= 0.6 || isSel)}
              {@const mx = (wall.a[0] + wall.b[0]) / 2}
              {@const my = (wall.a[1] + wall.b[1]) / 2}
              {@const ux = (wall.b[0] - wall.a[0]) / len}
              {@const uy = (wall.b[1] - wall.a[1]) / len}
              <text
                x={mx - uy * 0.36}
                y={my + ux * 0.36}
                text-anchor="middle"
                dominant-baseline="middle"
                font-size="0.24"
                font-weight={isSel ? '700' : '500'}
                font-family="ui-monospace, monospace"
                fill={isSel ? '#184e49' : '#5e7680'}
                paint-order="stroke"
                stroke="#fafaf6"
                stroke-width="0.09"
                pointer-events="none"
              >
                {formatLengthM(len)}
              </text>
            {/if}
          </g>
        {/each}

        <!-- Selected Wall Endpoint Handles (rendered on top of all walls) -->
        {#if selectedWall && selectedWall.level_id === activeLevelId}
          <circle
            cx={selectedWall.a[0]} cy={selectedWall.a[1]} r="0.18"
            fill="#ffffff" stroke="#20635c" stroke-width="0.07"
            class="fp-handle"
            role="button"
            tabindex="0"
            aria-label="Drag wall start endpoint"
            onpointerdown={e => { e.stopPropagation(); dragState = { kind: 'wall_end', id: selectedWall.id, end: 'a', moved: false }; }}
          />
          <circle
            cx={selectedWall.b[0]} cy={selectedWall.b[1]} r="0.18"
            fill="#ffffff" stroke="#20635c" stroke-width="0.07"
            class="fp-handle"
            role="button"
            tabindex="0"
            aria-label="Drag wall end endpoint"
            onpointerdown={e => { e.stopPropagation(); dragState = { kind: 'wall_end', id: selectedWall.id, end: 'b', moved: false }; }}
          />
        {/if}

        <!-- Selected Zone Vertex & Edge-Midpoint Handles (rendered on top of everything) -->
        {#if selectedZone && selectedZone.level_id === activeLevelId}
          {#each selectedZone.polygon as pt, idx (idx)}
            {@const nextPt = selectedZone.polygon[(idx + 1) % selectedZone.polygon.length]}
            {@const midX = (pt[0] + nextPt[0]) / 2}
            {@const midY = (pt[1] + nextPt[1]) / 2}
            <!-- Clickable midpoint (+) to add a new corner on this edge -->
            <g
              class="fp-mid-handle"
              role="button"
              tabindex="0"
              aria-label={`Insert zone corner on edge ${idx + 1}`}
              onpointerdown={e => { e.stopPropagation(); if (e.button === 0) insertZoneCorner(selectedZone, idx); }}
            >
              <circle cx={midX} cy={midY} r="0.13" fill="#e6f5f2" stroke="#20635c" stroke-width="0.04" />
              <line x1={midX - 0.06} y1={midY} x2={midX + 0.06} y2={midY} stroke="#20635c" stroke-width="0.035" />
              <line x1={midX} y1={midY - 0.06} x2={midX} y2={midY + 0.06} stroke="#20635c" stroke-width="0.035" />
            </g>
            <!-- Draggable corner handle (right-click to remove) -->
            <circle
              cx={pt[0]} cy={pt[1]} r="0.16"
              fill="#ffffff" stroke="#20635c" stroke-width="0.065"
              class="fp-handle"
              role="button"
              tabindex="0"
              aria-label={`Drag zone corner ${idx + 1}`}
              onpointerdown={e => { e.stopPropagation(); if (e.button === 0) dragState = { kind: 'zone_vertex', id: selectedZone.id, index: idx, moved: false }; }}
              oncontextmenu={e => { e.preventDefault(); e.stopPropagation(); removeZoneCorner(selectedZone, idx); }}
            />
          {/each}
        {/if}

        <!-- Selected Building Footprint Vertex & Edge-Midpoint Handles (works on Outdoor AND building levels!) -->
        {#if selectedBuilding && (!activeBuilding || activeBuilding.id === selectedBuilding.id)}
          {@const inLocal = Boolean(activeBuilding && activeBuilding.id === selectedBuilding.id)}
          {@const worldPts = inLocal ? selectedBuilding.footprint : selectedBuilding.footprint.map(p => localToSite(p, selectedBuilding))}
          <polygon
            points={polygonPointsAttr(worldPts)}
            fill="none"
            stroke="#20635c"
            stroke-width="0.1"
            stroke-dasharray="0.22 0.12"
            pointer-events="none"
          />
          {#each worldPts as pt, idx (idx)}
            {@const nextPt = worldPts[(idx + 1) % worldPts.length]}
            {@const midX = (pt[0] + nextPt[0]) / 2}
            {@const midY = (pt[1] + nextPt[1]) / 2}
            <g
              class="fp-mid-handle"
              role="button"
              tabindex="0"
              aria-label={`Insert building corner on edge ${idx + 1}`}
              onpointerdown={e => { e.stopPropagation(); if (e.button === 0) insertBuildingCorner(selectedBuilding, idx, inLocal); }}
            >
              <circle cx={midX} cy={midY} r={inLocal ? 0.14 : 0.22} fill="#e6f5f2" stroke="#20635c" stroke-width={inLocal ? 0.045 : 0.06} />
              <line x1={midX - (inLocal ? 0.065 : 0.1)} y1={midY} x2={midX + (inLocal ? 0.065 : 0.1)} y2={midY} stroke="#20635c" stroke-width={inLocal ? 0.038 : 0.055} />
              <line x1={midX} y1={midY - (inLocal ? 0.065 : 0.1)} x2={midX} y2={midY + (inLocal ? 0.065 : 0.1)} stroke="#20635c" stroke-width={inLocal ? 0.038 : 0.055} />
            </g>
            <circle
              cx={pt[0]} cy={pt[1]} r={inLocal ? 0.18 : 0.26}
              fill="#ffffff" stroke="#20635c" stroke-width={inLocal ? 0.07 : 0.09}
              class="fp-handle"
              role="button"
              tabindex="0"
              aria-label={`Drag building corner ${idx + 1}`}
              onpointerdown={e => { e.stopPropagation(); if (e.button === 0) dragState = { kind: 'building_vertex', id: selectedBuilding.id, index: idx, inLocalFrame: inLocal, moved: false }; }}
              oncontextmenu={e => { e.preventDefault(); e.stopPropagation(); removeBuildingCorner(selectedBuilding, idx); }}
            />
          {/each}
        {/if}

        <!-- Selected Level Custom Footprint Vertex & Edge-Midpoint Handles -->
        {#if selectedLevelFootprint && selectedLevelFootprint.id === activeLevelId && selectedLevelFootprint.footprint}
          {@const lvlPts = selectedLevelFootprint.footprint}
          <polygon
            points={polygonPointsAttr(lvlPts)}
            fill="none"
            stroke="#20635c"
            stroke-width="0.1"
            stroke-dasharray="0.22 0.12"
            pointer-events="none"
          />
          {#each lvlPts as pt, idx (idx)}
            {@const nextPt = lvlPts[(idx + 1) % lvlPts.length]}
            {@const midX = (pt[0] + nextPt[0]) / 2}
            {@const midY = (pt[1] + nextPt[1]) / 2}
            <g
              class="fp-mid-handle"
              role="button"
              tabindex="0"
              aria-label={`Insert floor corner on edge ${idx + 1}`}
              onpointerdown={e => { e.stopPropagation(); if (e.button === 0) insertLevelCorner(selectedLevelFootprint, idx, true); }}
            >
              <circle cx={midX} cy={midY} r="0.14" fill="#e6f5f2" stroke="#20635c" stroke-width="0.045" />
              <line x1={midX - 0.065} y1={midY} x2={midX + 0.065} y2={midY} stroke="#20635c" stroke-width="0.038" />
              <line x1={midX} y1={midY - 0.065} x2={midX} y2={midY + 0.065} stroke="#20635c" stroke-width="0.038" />
            </g>
            <circle
              cx={pt[0]} cy={pt[1]} r="0.18"
              fill="#ffffff" stroke="#20635c" stroke-width="0.07"
              class="fp-handle"
              role="button"
              tabindex="0"
              aria-label={`Drag floor corner ${idx + 1}`}
              onpointerdown={e => { e.stopPropagation(); if (e.button === 0) dragState = { kind: 'level_vertex', id: selectedLevelFootprint.id, index: idx, moved: false }; }}
              oncontextmenu={e => { e.preventDefault(); e.stopPropagation(); removeLevelCorner(selectedLevelFootprint, idx); }}
            />
          {/each}
        {/if}

        <!-- Live drawing previews -->
        {#if tool === 'wall' && wallStart && cursorM}
          {@const previewLen = distanceM(wallStart, cursorM)}
          <line x1={wallStart[0]} y1={wallStart[1]} x2={cursorM[0]} y2={cursorM[1]} stroke="#20635c" stroke-width="0.16" stroke-dasharray="0.18 0.1" pointer-events="none" />
          <text
            x={(wallStart[0] + cursorM[0]) / 2}
            y={(wallStart[1] + cursorM[1]) / 2 - 0.3}
            text-anchor="middle"
            font-size="0.32"
            font-weight="700"
            font-family="ui-monospace, monospace"
            fill="#19524c"
            pointer-events="none"
          >
            {formatLengthM(previewLen)}
          </text>
        {/if}

        {#if tool === 'zone_rect' && rectStart && cursorM}
          {@const x = Math.min(rectStart[0], cursorM[0])}
          {@const y = Math.min(rectStart[1], cursorM[1])}
          {@const w = Math.abs(cursorM[0] - rectStart[0])}
          {@const h = Math.abs(cursorM[1] - rectStart[1])}
          <rect {x} {y} width={w} height={h} fill="#20635c" fill-opacity="0.14" stroke="#20635c" stroke-width="0.06" stroke-dasharray="0.14 0.1" pointer-events="none" />
          <text x={x + w / 2} y={y + h / 2} text-anchor="middle" dominant-baseline="middle" font-size="0.32" font-weight="700" fill="#184e49" pointer-events="none">
            {w.toFixed(2)} × {h.toFixed(2)} m ({(w * h).toFixed(1)} m²)
          </text>
        {/if}

        {#if tool === 'zone_poly' && polyPoints.length > 0}
          <polyline
            points={polygonPointsAttr(cursorM ? [...polyPoints, cursorM] : polyPoints)}
            fill="none"
            stroke="#20635c"
            stroke-width="0.07"
            stroke-dasharray="0.15 0.08"
            pointer-events="none"
          />
          {#each polyPoints as pt, i}
            <circle cx={pt[0]} cy={pt[1]} r={i === 0 ? 0.18 : 0.11} fill={i === 0 ? '#20635c' : '#ffffff'} stroke="#20635c" stroke-width="0.05" pointer-events="none" />
          {/each}
        {/if}

        {#if hoveredOpeningPos}
          <circle cx={hoveredOpeningPos.pt[0]} cy={hoveredOpeningPos.pt[1]} r="0.18" fill="#2a8795" fill-opacity="0.35" stroke="#2a8795" stroke-width="0.06" pointer-events="none" />
        {/if}

        {#if tool === 'measure' && measurePoints.length > 0}
          {@const mStart = measurePoints[0]}
          {@const mEnd = measurePoints.length === 2 ? measurePoints[1] : cursorM}
          <circle cx={mStart[0]} cy={mStart[1]} r={canvasProjection.metersPerPx * 4.5} fill="#c45d3a" stroke="#ffffff" stroke-width={canvasProjection.metersPerPx * 1.5} pointer-events="none" />
          {#if mEnd}
            {@const mDist = distanceM(mStart, mEnd)}
            {@const mdx = Math.abs(mEnd[0] - mStart[0])}
            {@const mdy = Math.abs(mEnd[1] - mStart[1])}
            <line
              x1={mStart[0]} y1={mStart[1]} x2={mEnd[0]} y2={mEnd[1]}
              stroke="#c45d3a"
              stroke-width={canvasProjection.metersPerPx * 2}
              stroke-dasharray={`${canvasProjection.metersPerPx * 6} ${canvasProjection.metersPerPx * 4}`}
              pointer-events="none"
            />
            <circle cx={mEnd[0]} cy={mEnd[1]} r={canvasProjection.metersPerPx * 4.5} fill="#c45d3a" stroke="#ffffff" stroke-width={canvasProjection.metersPerPx * 1.5} pointer-events="none" />
            <text
              x={(mStart[0] + mEnd[0]) / 2}
              y={(mStart[1] + mEnd[1]) / 2 - canvasProjection.metersPerPx * 14}
              text-anchor="middle"
              font-size={canvasProjection.metersPerPx * 12}
              font-weight="700"
              font-family="ui-monospace, monospace"
              fill="#9e3d1e"
              paint-order="stroke"
              stroke="#ffffff"
              stroke-width={canvasProjection.metersPerPx * 4}
              pointer-events="none"
            >
              {mDist.toFixed(2)} m (ΔX {mdx.toFixed(2)} · ΔY {mdy.toFixed(2)})
            </text>
          {/if}
        {/if}

        {#if tool === 'calibrate' && calPoints.length > 0}
          {#each calPoints as cp}
            <circle cx={cp[0]} cy={cp[1]} r="0.16" fill="#c45d3a" stroke="#fff" stroke-width="0.05" />
          {/each}
          {#if calPoints.length === 2}
            <line x1={calPoints[0][0]} y1={calPoints[0][1]} x2={calPoints[1][0]} y2={calPoints[1][1]} stroke="#c45d3a" stroke-width="0.06" />
          {/if}
        {/if}

        {#if cursorM && tool !== 'select'}
          <circle cx={cursorM[0]} cy={cursorM[1]} r="0.09" fill="#20635c" pointer-events="none" />
        {/if}

        <!-- Origin (0,0) reference axes & live X/Y crosshair -->
        <g pointer-events="none">
          <!-- Subtle origin axes (x=0, y=0) -->
          <line
            x1={0} y1={canvasProjection.visMinY}
            x2={0} y2={canvasProjection.visMaxY}
            stroke="#20635c" stroke-opacity="0.22"
            stroke-width={canvasProjection.metersPerPx * 1.1}
            stroke-dasharray={`${canvasProjection.metersPerPx * 6} ${canvasProjection.metersPerPx * 4}`}
          />
          <line
            x1={canvasProjection.visMinX} y1={0}
            x2={canvasProjection.visMaxX} y2={0}
            stroke="#20635c" stroke-opacity="0.22"
            stroke-width={canvasProjection.metersPerPx * 1.1}
            stroke-dasharray={`${canvasProjection.metersPerPx * 6} ${canvasProjection.metersPerPx * 4}`}
          />

          <!-- Live cursor X/Y crosshair lines -->
          {#if cursorM}
            <line
              x1={cursorM[0]} y1={canvasProjection.visMinY}
              x2={cursorM[0]} y2={canvasProjection.visMaxY}
              stroke="#20635c" stroke-opacity="0.32"
              stroke-width={canvasProjection.metersPerPx}
              stroke-dasharray={`${canvasProjection.metersPerPx * 5} ${canvasProjection.metersPerPx * 4}`}
            />
            <line
              x1={canvasProjection.visMinX} y1={cursorM[1]}
              x2={canvasProjection.visMaxX} y2={cursorM[1]}
              stroke="#20635c" stroke-opacity="0.32"
              stroke-width={canvasProjection.metersPerPx}
              stroke-dasharray={`${canvasProjection.metersPerPx * 5} ${canvasProjection.metersPerPx * 4}`}
            />
          {/if}
        </g>
      </svg>

      <!-- Crisp screen-space metric rulers pinned to top and left canvas edges -->
      {#if canvasProjection.ready}
        <div class="fp-ruler-top" aria-hidden="true">
          {#each rulerGuide.xTicks as tick (tick.value)}
            <div class="fp-ruler-tick-x" class:origin={tick.value === 0} style={`left:${tick.px.toFixed(1)}px`}>
              <span class="fp-ruler-label-x">{tick.label}</span>
            </div>
          {/each}
          {#if cursorM && rulerGuide.cursorPx && rulerGuide.cursorPx[0] >= RULER_PX && rulerGuide.cursorPx[0] <= canvasSize.w}
            <div class="fp-ruler-badge-x" style={`left:${rulerGuide.cursorPx[0].toFixed(1)}px`}>
              {cursorM[0].toFixed(2)}
            </div>
          {/if}
        </div>

        <div class="fp-ruler-left" aria-hidden="true">
          {#each rulerGuide.yTicks as tick (tick.value)}
            <div class="fp-ruler-tick-y" class:origin={tick.value === 0} style={`top:${tick.py.toFixed(1)}px`}>
              <span class="fp-ruler-label-y">{tick.label}</span>
            </div>
          {/each}
          {#if cursorM && rulerGuide.cursorPx && rulerGuide.cursorPx[1] >= RULER_PX && rulerGuide.cursorPx[1] <= canvasSize.h}
            <div class="fp-ruler-badge-y" style={`top:${rulerGuide.cursorPx[1].toFixed(1)}px`}>
              {cursorM[1].toFixed(2)}
            </div>
          {/if}
        </div>

        <div class="fp-ruler-corner" aria-hidden="true">X/Y</div>
      {/if}

      <div class="fp-canvas-hud-bl">
        {#if cursorM}
          <span class="mono">X {cursorM[0].toFixed(2)} m · Y {cursorM[1].toFixed(2)} m</span>
        {/if}
        <span class="muted">· Wheel to zoom · Drag background to pan</span>
      </div>

      <div class="fp-zoom-controls">
        <button type="button" title="Zoom in" onclick={() => { view = { x: view.x + view.w * 0.1, y: view.y + view.h * 0.1, w: Math.max(0.5, view.w * 0.8), h: Math.max(0.4, view.h * 0.8) }; }}>+</button>
        <button type="button" title="Zoom out" onclick={() => { view = { x: view.x - view.w * 0.125, y: view.y - view.h * 0.125, w: Math.min(120, view.w * 1.25), h: Math.min(90, view.h * 1.25) }; }}>−</button>
        <button type="button" title="Fit to level" onclick={fitLevel}>Fit</button>
      </div>
    </div>

    <!-- Right Inspector Panel -->
    <aside class="fp-inspector">
      {#key activeLevelId}
        <FixtureGroup fixtures={levelFixtures} apply={(items,copy) => {
          pushUndo();
          const changes = new Map(items.map(f => [f.id,f]));
          draft.fixtures = copy
            ? [...draft.fixtures,...items.map(f => ({...f,id:uid('f')}))]
            : draft.fixtures.map(f => changes.get(f.id) ?? f);
        }} />
      {/key}
      {#if selectedWall}
        {@const wLen = distanceM(selectedWall.a, selectedWall.b)}
        <div class="fp-insp-head">
          <h4>Wall</h4>
          <div class="fp-inline-row">
            <button type="button" class="light fp-btn-xs" onclick={duplicateSelected} title="Duplicate (Ctrl+D)">Duplicate</button>
            <button type="button" class="danger fp-btn-xs" onclick={deleteSelected}>Delete</button>
          </div>
        </div>
        <div class="fp-inline-row">
          <button type="button" class="light fp-btn-xs" onclick={() => splitWallAtMidpoint(selectedWall)} disabled={wLen < 0.04}>Split wall in half</button>
        </div>
        <label>
          Wall material
          <input type="text" maxlength="64" value={selectedWall.material ?? ''} placeholder="Wood, concrete, glass…" onchange={e => {
            if (!selectedWall) return;
            pushUndo();
            selectedWall.material = e.currentTarget.value.trim() || null;
          }} />
        </label>
        <label>
          Parallel offset (m)
          <input type="number" bind:value={offsetM} step="0.01" />
        </label>
        <button class="light fp-btn-sm" disabled={!offsetM || !wLen} onclick={() => {
          if (!selectedWall) return;
          pushUndo();
          const added = parallelWall(selectedWall, offsetM, uid('w'));
          draft.walls.push(added);
          selection = {type:'wall',id:added.id};
        }}>Add parallel wall</button>
        <label>
          Exact length (m)
          <input
            type="number"
            step="0.01"
            min="0.01"
            value={roundM(wLen, 0.01)}
            onchange={e => updateWallLength(selectedWall, e.currentTarget.value)}
          />
        </label>
        <div class="fp-grid-2">
          <label>Start X (m)
            <input type="number" step="0.01" value={roundM(selectedWall.a[0], 0.01)} onchange={e => {
              const v = Number(e.currentTarget.value);
              if (Number.isFinite(v)) { pushUndo(); selectedWall.a = [v, selectedWall.a[1]]; draft.walls = [...draft.walls]; }
            }} />
          </label>
          <label>Start Y (m)
            <input type="number" step="0.01" value={roundM(selectedWall.a[1], 0.01)} onchange={e => {
              const v = Number(e.currentTarget.value);
              if (Number.isFinite(v)) { pushUndo(); selectedWall.a = [selectedWall.a[0], v]; draft.walls = [...draft.walls]; }
            }} />
          </label>
          <label>End X (m)
            <input type="number" step="0.01" value={roundM(selectedWall.b[0], 0.01)} onchange={e => {
              const v = Number(e.currentTarget.value);
              if (Number.isFinite(v)) { pushUndo(); selectedWall.b = [v, selectedWall.b[1]]; draft.walls = [...draft.walls]; }
            }} />
          </label>
          <label>End Y (m)
            <input type="number" step="0.01" value={roundM(selectedWall.b[1], 0.01)} onchange={e => {
              const v = Number(e.currentTarget.value);
              if (Number.isFinite(v)) { pushUndo(); selectedWall.b = [selectedWall.b[0], v]; draft.walls = [...draft.walls]; }
            }} />
          </label>
        </div>
        <div class="fp-grid-2">
          <label>
            Thickness (m)
            <input type="number" step="0.01" min="0.01" max="2" bind:value={selectedWall.thickness_m} oninput={() => { pushUndo(); draft.walls = [...draft.walls]; dirty = true; }} />
          </label>
          <label>
            Kind
            <select bind:value={selectedWall.kind} onchange={() => { pushUndo(); draft.walls = [...draft.walls]; dirty = true; }}>
              <option value="exterior">Exterior</option>
              <option value="interior">Interior</option>
              <option value="fence">Fence</option>
              <option value="retaining">Retaining</option>
            </select>
          </label>
        </div>

        <div class="fp-insp-subhead">
          <h5>Openings ({selectedWall.openings.length})</h5>
          <div class="fp-inline-row">
            <button type="button" class="light fp-btn-xs" onclick={() => addOpeningToWall(selectedWall, 'door')}>+ Door</button>
            <button type="button" class="light fp-btn-xs" onclick={() => addOpeningToWall(selectedWall, 'window')}>+ Win</button>
            <button type="button" class="light fp-btn-xs" onclick={() => addOpeningToWall(selectedWall, 'passage')}>+ Open</button>
          </div>
        </div>
        {#each selectedWall.openings as op, idx (op.id)}
          <div class="fp-opening-row">
            <div class="fp-opening-row-head">
              <strong>{op.kind}</strong>
              <button type="button" class="text-button danger-link" onclick={() => {
                pushUndo();
                selectedWall.openings = selectedWall.openings.filter((_, i) => i !== idx);
                draft.walls = [...draft.walls];
              }}>Remove</button>
            </div>
            <div class="fp-grid-2">
              <label>Offset (m)
                <input type="number" step="0.01" min="0" bind:value={op.offset_m} oninput={() => { pushUndo(); draft.walls = [...draft.walls]; dirty = true; }} />
              </label>
              <label>Width (m)
                <input type="number" step="0.01" min="0.01" bind:value={op.width_m} oninput={() => { pushUndo(); draft.walls = [...draft.walls]; dirty = true; }} />
              </label>
            </div>
            {#if op.kind === 'door'}
              <label>Swing
                <select bind:value={op.swing} onchange={() => { pushUndo(); draft.walls = [...draft.walls]; dirty = true; }}>
                  {#each SWINGS as sw}<option value={sw}>{sw}</option>{/each}
                </select>
              </label>
            {/if}
          </div>
        {:else}
          <p class="muted fp-hint">Click + Door / + Win above, or pick an opening tool and click the wall.</p>
        {/each}

      {:else if selectedZone}
        {@const resolved = resolvedPaths.get(selectedZone.id)}
        {@const zb = zoneBounds(selectedZone)}
        <div class="fp-insp-head">
          <h4>Zone</h4>
          <div class="fp-inline-row">
            <button type="button" class="light fp-btn-xs" onclick={duplicateSelected} title="Duplicate (Ctrl+D)">Duplicate</button>
            <button type="button" class="danger fp-btn-xs" onclick={deleteSelected}>Delete</button>
          </div>
        </div>
        <div class="fp-path-preview mono">{resolved?.dotted ?? selectedZone.slug}</div>
        <label>
          Display name
          <input type="text" bind:value={selectedZone.name} oninput={() => { pushUndo(); draft.zones = [...draft.zones]; dirty = true; }} />
        </label>
        <label>
          Location slug (unique in sibling level)
          <div class="fp-inline-row">
            <input type="text" class="mono" bind:value={selectedZone.slug} oninput={() => { pushUndo(); draft.zones = [...draft.zones]; dirty = true; }} />
            <button type="button" class="light fp-btn-sm" onclick={() => { pushUndo(); selectedZone.slug = slugifySegment(selectedZone.name); draft.zones = [...draft.zones]; dirty = true; }}>Auto</button>
          </div>
        </label>
        <label>
          Parent zone (nest or leave None for overlapping)
          <select value={selectedZone.parent_id ?? ''} onchange={e => {
            pushUndo();
            selectedZone.parent_id = e.currentTarget.value || null;
            draft.zones = [...draft.zones];
          }}>
            <option value="">None (direct under level prefix)</option>
            {#each levelZones.filter(z => z.id !== selectedZone.id) as other (other.id)}
              <option value={other.id}>{other.name} ({resolvedPaths.get(other.id)?.dotted ?? other.slug})</option>
            {/each}
          </select>
        </label>
        <label>
          Kind
          <select bind:value={selectedZone.kind} onchange={() => { pushUndo(); draft.zones = [...draft.zones]; dirty = true; }}>
            {#each ZONE_KINDS as zk}<option value={zk}>{zk}</option>{/each}
          </select>
        </label>
        {#if isAxisAlignedRect(selectedZone.polygon)}
          <div class="fp-grid-2">
            <label>Width (m)
              <input type="number" step="0.01" min="0.01" value={zb.width} onchange={e => resizeRectZone(selectedZone, Number(e.currentTarget.value), zb.height)} />
            </label>
            <label>Depth (m)
              <input type="number" step="0.01" min="0.01" value={zb.height} onchange={e => resizeRectZone(selectedZone, zb.width, Number(e.currentTarget.value))} />
            </label>
          </div>
        {/if}
        <div class="fp-inline-row">
          <button type="button" class="light fp-btn-xs" onclick={() => splitLongestZoneEdge(selectedZone)}>+ Add corner</button>
          {#if selectedZone.polygon.length > 3}
            <button type="button" class="light fp-btn-xs" onclick={() => {
              pushUndo();
              selectedZone.polygon = selectedZone.polygon.slice(0, -1);
              draft.zones = [...draft.zones];
            }}>Remove corner</button>
          {/if}
        </div>
        <p class="muted fp-hint">Drag corners on canvas to reshape · Area: <strong>{polygonAreaM2(selectedZone.polygon).toFixed(2)} m²</strong></p>

      {:else if selectedFixture}
        <div class="fp-insp-head">
          <h4>Fixture</h4>
          <div class="fp-inline-row">
            <button type="button" class="light fp-btn-xs" onclick={duplicateSelected} title="Duplicate (Ctrl+D)">Duplicate</button>
            <button type="button" class="danger fp-btn-xs" onclick={deleteSelected}>Delete</button>
          </div>
        </div>
        <label>Label
          <input type="text" bind:value={selectedFixture.label} oninput={() => { pushUndo(); draft.fixtures = [...draft.fixtures]; dirty = true; }} />
        </label>
        <label>Kind
          <select bind:value={selectedFixture.kind} onchange={() => { pushUndo(); draft.fixtures = [...draft.fixtures]; dirty = true; }}>
            {#each FIXTURE_GROUPS as group (group.label)}
              <optgroup label={group.label}>
                {#each group.items as item (item.kind)}
                  <option value={item.kind}>{item.label}</option>
                {/each}
              </optgroup>
            {/each}
          </select>
        </label>
        <div class="fp-grid-2">
          <label>X (m)<input type="number" step="0.01" bind:value={selectedFixture.x_m} oninput={() => { pushUndo(); draft.fixtures = [...draft.fixtures]; dirty = true; }} /></label>
          <label>Y (m)<input type="number" step="0.01" bind:value={selectedFixture.y_m} oninput={() => { pushUndo(); draft.fixtures = [...draft.fixtures]; dirty = true; }} /></label>
          <label>Width (m)<input type="number" step="0.01" min="0.01" bind:value={selectedFixture.width_m} oninput={() => { pushUndo(); draft.fixtures = [...draft.fixtures]; dirty = true; }} /></label>
          <label>Height (m)<input type="number" step="0.01" min="0.01" bind:value={selectedFixture.height_m} oninput={() => { pushUndo(); draft.fixtures = [...draft.fixtures]; dirty = true; }} /></label>
        </div>
        <label>Rotation (°)
          <div class="fp-inline-row">
            <input type="number" step="15" bind:value={selectedFixture.rotation_deg} oninput={() => { pushUndo(); draft.fixtures = [...draft.fixtures]; dirty = true; }} />
            <button type="button" class="light fp-btn-sm" onclick={() => rotateSelectedFixture(90)} title="Rotate 90° (R)">↻ 90°</button>
          </div>
        </label>
        {#if selectedFixture.kind === 'stairs'}
          <label>Connects to level
            <select value={selectedFixture.connects_level_id ?? ''} onchange={e => {
              pushUndo();
              selectedFixture.connects_level_id = e.currentTarget.value || null;
              draft.fixtures = [...draft.fixtures];
              dirty = true;
            }}>
              <option value="">None</option>
              {#each draft.levels.filter(l => l.id !== activeLevelId) as lvl (lvl.id)}
                <option value={lvl.id}>{lvl.name}</option>
              {/each}
            </select>
          </label>
        {/if}

      {:else if selectedBuilding}
        {@const bb = buildingBounds(selectedBuilding)}
        <div class="fp-insp-head">
          <h4>Building · {selectedBuilding.name}</h4>
          <button type="button" class="danger fp-btn-xs" onclick={() => deleteBuilding(selectedBuilding.id)}>Delete</button>
        </div>
        <label>Name
          <input type="text" bind:value={selectedBuilding.name} oninput={() => { pushUndo(); draft.buildings = [...draft.buildings]; dirty = true; }} />
        </label>
        <div class="fp-grid-2">
          <label>Site X (m)
            <input type="number" step="0.01" bind:value={selectedBuilding.origin_m[0]} oninput={() => { pushUndo(); draft.buildings = [...draft.buildings]; dirty = true; }} />
          </label>
          <label>Site Y (m)
            <input type="number" step="0.01" bind:value={selectedBuilding.origin_m[1]} oninput={() => { pushUndo(); draft.buildings = [...draft.buildings]; dirty = true; }} />
          </label>
          {#if isAxisAlignedRect(selectedBuilding.footprint)}
            <label>Footprint W (m)
              <input type="number" step="0.01" min="0.01" value={roundM(bb.width, 0.01)} onchange={e => resizeBuildingFootprint(selectedBuilding, Number(e.currentTarget.value), bb.height)} />
            </label>
            <label>Footprint D (m)
              <input type="number" step="0.01" min="0.01" value={roundM(bb.height, 0.01)} onchange={e => resizeBuildingFootprint(selectedBuilding, bb.width, Number(e.currentTarget.value))} />
            </label>
          {/if}
        </div>
        <label>Rotation (°)
          <input type="number" step="5" bind:value={selectedBuilding.rotation_deg} oninput={() => { pushUndo(); draft.buildings = [...draft.buildings]; dirty = true; }} />
        </label>

        <h5>Footprint shape ({selectedBuilding.footprint.length} corners · {polygonAreaM2(selectedBuilding.footprint).toFixed(1)} m²)</h5>
        <p class="muted fp-hint">
          Click any <strong>+</strong> dot on an edge to add a corner (for a vindfang or side wing), drag white circles to shape, right-click a corner to remove.
        </p>
        <div class="fp-inline-row">
          <button type="button" class="light fp-btn-xs" onclick={() => insertBuildingCorner(selectedBuilding, 0)}>+ Add corner</button>
          {#if selectedBuilding.footprint.length > 3}
            <button type="button" class="light fp-btn-xs" onclick={() => removeBuildingCorner(selectedBuilding, selectedBuilding.footprint.length - 1)}>Remove corner</button>
          {/if}
        </div>
        <div class="fp-tool-group">
          {#if activeLevel?.building_id === selectedBuilding.id}
            <button type="button" class="light fp-btn-sm" onclick={() => syncExteriorWallsToFootprint(selectedBuilding, true)}>
              Sync exterior walls on this floor
            </button>
          {/if}
          <button type="button" class="light fp-btn-sm" onclick={() => syncExteriorWallsToFootprint(selectedBuilding, false)}>
            Sync exterior walls on all floors
          </button>
        </div>
        <p class="muted fp-hint">Syncing replaces only exterior walls to match the footprint while keeping interior walls and zones.</p>

      {:else if selectedLevelFootprint && selectedLevelFootprint.footprint}
        {@const lb = polyBounds(selectedLevelFootprint.footprint)}
        {@const lvlBld = selectedLevelFootprint.building_id ? draft.buildings.find(b => b.id === selectedLevelFootprint.building_id) ?? null : null}
        <div class="fp-insp-head">
          <h4>Floor shape · {selectedLevelFootprint.name}</h4>
          <button type="button" class="text-button" onclick={() => { selection = null; }}>Done</button>
        </div>
        <p class="muted fp-hint">
          Custom slab for this floor only ({selectedLevelFootprint.footprint.length} corners · {polygonAreaM2(selectedLevelFootprint.footprint).toFixed(1)} m²).
          Lower building areas outside this slab render as a hatched roof.
        </p>
        <div class="fp-grid-2">
          <label>Left X (m)
            <input type="number" step="0.01" value={roundM(lb.minX, 0.01)} onchange={e => setLevelFootprintRect(selectedLevelFootprint, Number(e.currentTarget.value), lb.minY, lb.width, lb.height)} />
          </label>
          <label>Top Y (m)
            <input type="number" step="0.01" value={roundM(lb.minY, 0.01)} onchange={e => setLevelFootprintRect(selectedLevelFootprint, lb.minX, Number(e.currentTarget.value), lb.width, lb.height)} />
          </label>
          <label>Width (m)
            <input type="number" step="0.01" min="0.01" value={lb.width} onchange={e => setLevelFootprintRect(selectedLevelFootprint, lb.minX, lb.minY, Number(e.currentTarget.value), lb.height)} />
          </label>
          <label>Depth (m)
            <input type="number" step="0.01" min="0.01" value={lb.height} onchange={e => setLevelFootprintRect(selectedLevelFootprint, lb.minX, lb.minY, lb.width, Number(e.currentTarget.value))} />
          </label>
        </div>
        <p class="muted fp-hint">Tip: typing Width/Depth snaps to a clean rectangle; or drag any corner / click <strong>+</strong> midpoints for a custom polygon (right-click corner to remove).</p>
        <div class="fp-inline-row">
          <button type="button" class="light fp-btn-xs" onclick={() => insertLevelCorner(selectedLevelFootprint, 0)}>+ Add corner</button>
          {#if selectedLevelFootprint.footprint.length > 3}
            <button type="button" class="light fp-btn-xs" onclick={() => removeLevelCorner(selectedLevelFootprint, selectedLevelFootprint.footprint!.length - 1)}>Remove corner</button>
          {/if}
        </div>
        {#if lvlBld}
          <button type="button" class="light fp-btn-sm" onclick={() => syncExteriorWallsToFootprint(lvlBld, true)}>
            Sync exterior walls on this floor
          </button>
        {/if}
        <button type="button" class="text-button danger-link" onclick={() => resetLevelFootprint(selectedLevelFootprint)}>
          Reset to full building footprint
        </button>

      {:else}
        <div class="fp-insp-head">
          <h4>Active level</h4>
          {#if activeLevel && draft.levels.length > 1}
            <button type="button" class="danger fp-btn-xs" onclick={() => deleteLevel(activeLevel.id)}>Delete story</button>
          {/if}
        </div>
        {#if activeLevel}
          {#if activeBuilding}
            <div class="fp-tool-group">
              <button type="button" class="light fp-btn-sm" onclick={() => startCustomLevelFootprint(activeLevel, activeBuilding)}>
                {activeLevel.footprint
                  ? `Edit this floor's custom shape (${activeLevel.footprint.length} corners)`
                  : 'Customize this floor’s shape (smaller / different)'}
              </button>
              <button type="button" class="light fp-btn-sm" onclick={() => { selection = { type: 'building', id: activeBuilding.id }; }}>
                Edit {activeBuilding.name} footprint ({activeBuilding.footprint.length} corners)
              </button>
            </div>
          {/if}
          <label>Level name
            <input type="text" bind:value={activeLevel.name} oninput={() => { pushUndo(); draft.levels = [...draft.levels]; dirty = true; }} />
          </label>
          {#if activeLevel.building_id}
            <label>Floor
              <select value={String(activeLevel.ordinal)} onchange={e => {
                pushUndo();
                activeLevel.ordinal = Number(e.currentTarget.value);
                draft.levels = [...draft.levels];
              }}>
                {#each FLOOR_OPTIONS as opt (opt.ordinal)}
                  <option value={String(opt.ordinal)}>{opt.label}</option>
                {/each}
              </select>
            </label>
            <p class="muted fp-hint">1st floor = ground level, 2nd floor = one above.</p>
          {/if}
          <label>Ceiling height (m)
            <input type="number" step="0.01" min="0.01" max="50" value={activeLevel.ceiling_height_m ?? ''} onchange={e => {
              if (!activeLevel) return;
              pushUndo();
              activeLevel.ceiling_height_m = e.currentTarget.value ? Number(e.currentTarget.value) : null;
            }} />
          </label>
          <label>Elevation (m)
            <input type="number" step="0.01" bind:value={activeLevel.elevation_m} oninput={() => { pushUndo(); draft.levels = [...draft.levels]; dirty = true; }} />
          </label>
          <label>Path prefix (dot-separated)
            <input
              type="text"
              class="mono"
              value={activeLevel.path_prefix.join('.')}
              onchange={e => {
                pushUndo();
                activeLevel.path_prefix = e.currentTarget.value.split('.').map(s => slugifySegment(s)).filter(Boolean);
                draft.levels = [...draft.levels];
              }}
            />
          </label>
        {/if}

        <h5>Buildings ({draft.buildings.length})</h5>
        <div class="fp-struct-list">
          {#each draft.buildings as bld (bld.id)}
            <div class="fp-struct-row">
              <button type="button" class="text-button" onclick={() => { selection = { type: 'building', id: bld.id }; }}>
                {bld.name}
              </button>
              <button type="button" class="text-button danger-link" onclick={() => deleteBuilding(bld.id)}>Delete</button>
            </div>
          {:else}
            <p class="muted fp-hint">No buildings yet — click + Building above.</p>
          {/each}
        </div>

        <h5>Property lot</h5>
        <label>Plan name
          <input type="text" bind:value={draft.name} oninput={() => { pushUndo(); dirty = true; }} />
        </label>
        <div class="fp-grid-3">
          <label>W (m)<input type="number" step="0.01" min="0.01" bind:value={draft.site.width_m} oninput={() => { pushUndo(); dirty = true; }} /></label>
          <label>H (m)<input type="number" step="0.01" min="0.01" bind:value={draft.site.height_m} oninput={() => { pushUndo(); dirty = true; }} /></label>
          <label>North °<input type="number" step="5" bind:value={draft.site.north_deg} oninput={() => { pushUndo(); dirty = true; }} /></label>
        </div>

        {#if validationErrors.length > 0}
          <div class="fp-val-list">
            <h5>Validation issues</h5>
            <ul>
              {#each validationErrors as err}<li>{err}</li>{/each}
            </ul>
          </div>
        {/if}
      {/if}
    </aside>
  </div>
</section>
