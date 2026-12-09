<script lang="ts">
  import { onMount } from 'svelte';
  import FloorPlanEditor from './components/floorplan/FloorPlanEditor.svelte';
  import type { Point2D, SitePlan } from './siteplan/schema.ts';
  import {
    createBlankSitePlan, createSampleSitePlan, floorLabel, validateSitePlan,
  } from './siteplan/schema.ts';
  import { buildingBounds } from './siteplan/geometry.ts';
  import {
    exportSitePlanSvg, renderArchitecturalBaseSvg, renderArchitecturalDefs,
  } from './siteplan/svg.ts';

  type PlanSummary = {
    id: string;
    name: string;
    is_default: boolean;
    revision: number;
    etag: string;
    updated_at: string;
    updated_by: string;
  };

  type PlanEnvelope = PlanSummary & { plan: SitePlan };
  type RevisionSummary = { revision: number; updated_at: string; updated_by: string };

  let auth = $state<'checking' | 'signed-out' | 'signed-in'>('checking');
  let token = $state('');
  let loginError = $state('');
  let busy = $state(false);

  let plans = $state<PlanSummary[]>([]);
  let activeId = $state<string>('');
  let activeEnvelope = $state<PlanEnvelope | null>(null);
  let history = $state<RevisionSummary[]>([]);
  let showHistory = $state(false);
  let mode = $state<'preview' | 'edit'>('preview');
  let editorSessionKey = $state(0);
  let error = $state('');
  let notice = $state('');

  // Create new plan modal
  let showNewModal = $state(false);
  let newPlanId = $state('home');
  let newPlanName = $state('Home Property');
  let newPlanTemplate = $state<'sample' | 'blank' | 'import'>('sample');
  let newPlanDefault = $state(true);
  let importedPlan = $state<SitePlan | null>(null);
  let importFile = $state<File | null>(null);
  let importUnit = $state<'m' | 'cm' | 'mm' | 'in' | 'ft'>('m');
  let importPxPerMeter = $state(100);
  let importStats = $state<Record<string, number> | null>(null);
  let importWarnings = $state<string[]>([]);
  let importBusy = $state(false);

  // Delete confirmation
  let confirmDelete = $state(false);

  // Preview viewport state
  let scope = $state<string>('overview');
  let activeOrdinal = $state<number>(0);
  let activeLevelId = $state<string | null>(null);
  let showDimensions = $state(true);
  let showZones = $state(true);
  let showOnionSkin = $state(false);
  let svgEl: SVGSVGElement | undefined = $state();
  let view = $state({ x: -1.6, y: -1.8, w: 32, h: 24 });
  let panState = $state<{ startClient: Point2D; startView: { x: number; y: number } } | null>(null);

  const plan = $derived(activeEnvelope?.plan ?? null);
  const storyOrdinals = $derived.by(() => {
    if (!plan) return [] as number[];
    const set = new Set<number>();
    for (const lvl of plan.levels) if (lvl.building_id) set.add(lvl.ordinal);
    return [...set].sort((a, b) => b - a);
  });
  const scopedLevels = $derived.by(() => {
    if (!plan || scope === 'overview') return [];
    return plan.levels.filter(l => l.building_id === scope).sort((a, b) => b.ordinal - a.ordinal);
  });
  const currentLevel = $derived.by(() => {
    if (!plan) return null;
    if (scope === 'overview') return plan.levels.find(l => !l.building_id) ?? null;
    return scopedLevels.find(l => l.id === activeLevelId)
      ?? scopedLevels.find(l => l.ordinal === activeOrdinal)
      ?? scopedLevels[0] ?? null;
  });
  const baseSvg = $derived.by(() => {
    if (!plan) return '';
    return renderArchitecturalBaseSvg(plan, {
      scope,
      ordinal: activeOrdinal,
      levelId: scope === 'overview' ? null : currentLevel?.id ?? null,
      showDimensions,
      showZones,
      showOnionSkin,
      defsPrefix: 'sp',
    });
  });

  async function api<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
    const headers: Record<string, string> = {};
    if (method !== 'GET') headers['X-Siteplan-Write'] = '1';
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    const res = await fetch('/api/v1' + path, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    if (!res.ok) {
      if (res.status === 401 && auth === 'signed-in') auth = 'signed-out';
      const payload = await res.json().catch(() => null);
      throw new Error(typeof payload?.detail === 'string' ? payload.detail : res.statusText);
    }
    return res.json();
  }

  function fitToView() {
    if (!plan) return;
    if (scope === 'overview') {
      view = { x: -1.6, y: -1.8, w: plan.site.width_m + 3.2, h: plan.site.height_m + 3.4 };
    } else {
      const bld = plan.buildings.find(b => b.id === scope);
      if (bld) {
        const b = buildingBounds(bld);
        view = { x: b.minX - 1.4, y: b.minY - 1.4, w: Math.max(6, b.width + 2.8), h: Math.max(5, b.height + 2.8) };
      }
    }
  }

  $effect(() => {
    if (!plan) return;
    void scope;
    void activeEnvelope?.id;
    fitToView();
  });

  async function loadPlans(selectId?: string) {
    error = '';
    const list = await api<PlanSummary[]>('/plans');
    plans = list;
    const urlPlan = new URLSearchParams(window.location.search).get('plan');
    const targetId = selectId
      ?? (activeId && list.some(p => p.id === activeId) ? activeId : null)
      ?? (urlPlan && list.some(p => p.id === urlPlan) ? urlPlan : null)
      ?? list.find(p => p.is_default)?.id
      ?? list[0]?.id
      ?? '';
    activeId = targetId;
    if (targetId) {
      await loadPlan(targetId);
    } else {
      activeEnvelope = null;
      history = [];
    }
  }

  async function loadPlan(id: string) {
    error = '';
    activeEnvelope = await api<PlanEnvelope>('/plans/' + encodeURIComponent(id));
    activeId = id;
    scope = 'overview';
    activeOrdinal = 0;
    activeLevelId = null;
    history = await api<RevisionSummary[]>('/plans/' + encodeURIComponent(id) + '/history');
  }

  async function signIn(event: SubmitEvent) {
    event.preventDefault();
    busy = true;
    loginError = '';
    try {
      await api('/session', 'POST', { token });
      token = '';
      auth = 'signed-in';
      await loadPlans();
    } catch (err) {
      loginError = err instanceof Error ? err.message : 'Sign-in failed';
    } finally {
      busy = false;
    }
  }

  async function signOut() {
    await api('/session', 'DELETE').catch(() => {});
    auth = 'signed-out';
    plans = [];
    activeEnvelope = null;
  }

  async function createNewPlan(event: SubmitEvent) {
    event.preventDefault();
    error = '';
    const slug = newPlanId.trim().toLowerCase().replace(/[^a-z0-9_-]+/g, '-').replace(/^-+|-+$/g, '');
    if (!slug) { error = 'Enter a plan slug (e.g. home or cabin).'; return; }
    let created: SitePlan;
    if (newPlanTemplate === 'import') {
      if (!importedPlan) { error = 'Choose a floor plan file (.json, .sh3d, .dxf, or .svg) to import.'; return; }
      created = structuredClone($state.snapshot(importedPlan));
    } else {
      created = newPlanTemplate === 'sample' ? createSampleSitePlan() : createBlankSitePlan();
    }
    if (newPlanName.trim()) created.name = newPlanName.trim();
    busy = true;
    try {
      const qs = newPlanDefault ? '?set_default=true' : '';
      const saved = await api<PlanEnvelope>(`/plans/${encodeURIComponent(slug)}${qs}`, 'PUT', created);
      showNewModal = false;
      importedPlan = null;
      importFile = null;
      importStats = null;
      importWarnings = [];
      await loadPlans(saved.id);
      if (newPlanTemplate === 'blank') {
        editorSessionKey += 1;
        mode = 'edit';
      } else {
        mode = 'preview';
      }
      notice = `Created plan "${saved.name}" (${saved.id}).`;
    } catch (err) {
      error = err instanceof Error ? err.message : 'Failed to create plan';
    } finally {
      busy = false;
    }
  }

  async function saveActivePlan(nextPlan: SitePlan) {
    if (!activeId) return;
    error = '';
    const saved = await api<PlanEnvelope>(`/plans/${encodeURIComponent(activeId)}`, 'PUT', nextPlan);
    activeEnvelope = saved;
    const [list, hist] = await Promise.all([
      api<PlanSummary[]>('/plans'),
      api<RevisionSummary[]>('/plans/' + encodeURIComponent(saved.id) + '/history'),
    ]);
    plans = list;
    history = hist;
    notice = `Saved ${saved.name} (rev ${saved.revision}).`;
  }

  async function makeDefault() {
    if (!activeId) return;
    error = '';
    await api(`/plans/${encodeURIComponent(activeId)}/default`, 'POST');
    await loadPlans(activeId);
    notice = `"${activeEnvelope?.name}" is now the default plan.`;
  }

  async function deleteActivePlan() {
    if (!activeId) return;
    busy = true;
    error = '';
    try {
      await api(`/plans/${encodeURIComponent(activeId)}`, 'DELETE');
      confirmDelete = false;
      mode = 'preview';
      activeId = '';
      await loadPlans();
      notice = 'Plan deleted.';
    } catch (err) {
      error = err instanceof Error ? err.message : 'Failed to delete plan';
    } finally {
      busy = false;
    }
  }

  async function restoreRev(rev: number) {
    if (!activeId) return;
    error = '';
    const restored = await api<PlanEnvelope>(`/plans/${encodeURIComponent(activeId)}/restore/${rev}`, 'POST');
    activeEnvelope = restored;
    editorSessionKey += 1;
    await loadPlans(activeId);
    showHistory = false;
    notice = `Restored revision ${rev} as revision ${restored.revision}.`;
  }

  function exportJson() {
    if (!plan) return;
    const blob = new Blob([JSON.stringify(plan, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${activeId || 'siteplan'}.siteplan.v1.json`;
    a.click();
    URL.revokeObjectURL(url);
  }

  function exportSvg() {
    if (!plan) return;
    const svg = exportSitePlanSvg(plan, [], {
      levelId: scope === 'overview' ? null : currentLevel?.id ?? null,
      ordinal: activeOrdinal,
      showDimensions,
    });
    const blob = new Blob([svg], { type: 'image/svg+xml' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${activeId || 'siteplan'}.svg`;
    a.click();
    URL.revokeObjectURL(url);
  }

  async function parseImportFile(file: File) {
    error = '';
    importStats = null;
    importWarnings = [];
    importedPlan = null;
    const ext = file.name.includes('.') ? file.name.split('.').pop()!.toLowerCase() : '';
    if (ext === 'json') {
      try {
        const parsed = JSON.parse(await file.text()) as SitePlan;
        const errs = validateSitePlan(parsed);
        if (errs.length) throw new Error(errs[0]);
        importedPlan = parsed;
        if (parsed.name) newPlanName = parsed.name;
        importStats = {
          levels: parsed.levels.filter(l => l.building_id).length,
          walls: parsed.walls.length,
          zones: parsed.zones.length,
          fixtures: parsed.fixtures.length,
        };
      } catch (err) {
        error = err instanceof Error ? err.message : 'Invalid siteplan.v1 JSON';
      }
      return;
    }

    importBusy = true;
    try {
      const qs = new URLSearchParams({
        filename: file.name,
        unit: importUnit,
        px_per_meter: String(importPxPerMeter || 100),
      });
      if (newPlanName.trim()) qs.set('name', newPlanName.trim());
      const res = await fetch('/api/v1/import?' + qs.toString(), {
        method: 'POST',
        headers: {
          'X-Siteplan-Write': '1',
          'Content-Type': 'application/octet-stream',
        },
        body: await file.arrayBuffer(),
      });
      if (!res.ok) {
        const payload = await res.json().catch(() => null);
        throw new Error(typeof payload?.detail === 'string' ? payload.detail : res.statusText);
      }
      const data = await res.json() as { plan: SitePlan; warnings: string[]; stats: Record<string, number> };
      importedPlan = data.plan;
      importStats = data.stats;
      importWarnings = data.warnings;
      if (data.plan.name && (!newPlanName.trim() || newPlanName === 'Home Property' || newPlanName === 'New Property')) {
        newPlanName = data.plan.name;
      }
    } catch (err) {
      error = err instanceof Error ? err.message : 'Failed to import floor plan file';
    } finally {
      importBusy = false;
    }
  }

  async function onImportFile(event: Event) {
    const input = event.currentTarget as HTMLInputElement;
    const file = input.files?.[0];
    if (!file) return;
    importFile = file;
    await parseImportFile(file);
  }

  function handlePreviewWheel(event: WheelEvent) {
    event.preventDefault();
    if (!svgEl) return;
    const factor = event.deltaY > 0 ? 1.14 : 0.88;
    const rect = svgEl.getBoundingClientRect();
    const scale = Math.max(view.w / rect.width, view.h / rect.height);
    const mx = view.x + (event.clientX - rect.left - (rect.width - view.w / scale) / 2) * scale;
    const my = view.y + (event.clientY - rect.top - (rect.height - view.h / scale) / 2) * scale;
    const nw = Math.max(2.5, Math.min(90, view.w * factor));
    const nh = Math.max(2, Math.min(70, view.h * factor));
    view = { x: mx - ((mx - view.x) / view.w) * nw, y: my - ((my - view.y) / view.h) * nh, w: nw, h: nh };
  }

  function handlePreviewClick(event: MouseEvent) {
    const bldEl = (event.target as Element | null)?.closest('[data-open-building]');
    const bId = bldEl?.getAttribute('data-open-building');
    if (bId) scope = bId;
  }

  onMount(async () => {
    try {
      await api('/session');
      auth = 'signed-in';
      await loadPlans();
    } catch {
      auth = 'signed-out';
    }
  });
</script>

{#if auth === 'checking'}
  <main class="login"><div class="login-card">Connecting to Siteplan…</div></main>
{:else if auth === 'signed-out'}
  <main class="login">
    <form class="login-card" onsubmit={signIn}>
      <div class="brand-mark">⊞</div>
      <h1>Siteplan Studio</h1>
      <p class="muted">Central metric floor plan service for Homelab &amp; Chains Automation.</p>
      <label>Admin token
        <input type="password" bind:value={token} autocomplete="current-password" required />
      </label>
      {#if loginError}<p class="error" role="alert">{loginError}</p>{/if}
      <button type="submit" class="primary" disabled={busy || !token}>Sign in</button>
    </form>
  </main>
{:else}
  <div class="sp-app">
    <header class="sp-topbar">
      <div class="sp-brand">
        <span class="brand-mark">⊞</span>
        <div>
          <strong>Siteplan</strong>
          <span class="muted">Property floor plan registry</span>
        </div>
      </div>

      <div class="sp-plan-switcher">
        {#if plans.length > 0}
          <select aria-label="Active property plan" value={activeId} onchange={e => { editorSessionKey += 1; void loadPlan(e.currentTarget.value); }}>
            {#each plans as p (p.id)}
              <option value={p.id}>{p.name} ({p.id}){p.is_default ? ' ★ default' : ''}</option>
            {/each}
          </select>
        {/if}
        <button type="button" class="primary fp-btn-sm" onclick={() => {
          newPlanId = plans.length === 0 ? 'home' : `site_${plans.length + 1}`;
          newPlanName = plans.length === 0 ? 'Home Property' : 'New Property';
          newPlanDefault = plans.length === 0;
          newPlanTemplate = 'sample';
          importedPlan = null;
          importFile = null;
          importStats = null;
          importWarnings = [];
          showNewModal = true;
        }}>+ New plan</button>
        {#if activeEnvelope && !activeEnvelope.is_default}
          <button type="button" class="light fp-btn-sm" onclick={makeDefault}>Set as default</button>
        {/if}
        {#if activeEnvelope}
          <button type="button" class="light fp-btn-sm" onclick={() => { showHistory = !showHistory; }}>
            History (r{activeEnvelope.revision})
          </button>
        {/if}
      </div>

      <div class="sp-top-actions">
        <a href="/api/v1/docs" target="_blank" rel="noreferrer" class="text-button">API</a>
        <button type="button" class="light fp-btn-sm" onclick={signOut}>Sign out</button>
      </div>
    </header>

    <main class="sp-main">
      {#if error}<p class="error" role="alert">{error}</p>{/if}
      {#if notice}<p class="notice" role="status">{notice}</p>{/if}

      {#if showHistory && activeEnvelope}
        <section class="card sp-history-bar">
          <div class="sp-history-head">
            <strong>Revision history · {activeEnvelope.name}</strong>
            <button type="button" class="close" onclick={() => { showHistory = false; }}>×</button>
          </div>
          <div class="sp-history-list">
            {#each history as item (item.revision)}
              <div class="sp-history-row">
                <span class="mono">rev {item.revision}</span>
                <span class="muted">{new Date(item.updated_at).toLocaleString()}</span>
                <span class="muted">{item.updated_by}</span>
                {#if item.revision !== activeEnvelope.revision}
                  <button type="button" class="light fp-btn-xs" onclick={() => void restoreRev(item.revision)}>Restore</button>
                {:else}
                  <span class="tag status-ok">Current</span>
                {/if}
              </div>
            {/each}
          </div>
        </section>
      {/if}

      {#if !plan}
        <section class="card fp-empty-card">
          <div class="fp-empty-inner">
            <div class="fp-empty-badge">siteplan.v1 · central registry</div>
            <h2>No floor plans created yet</h2>
            <p class="muted">
              Create your primary property plan (marked as <strong>default</strong>) and any additional properties
              (cabin, annex, workshop). Both <strong>Homelab Network</strong> and <strong>Chains Automation</strong>
              sync automatically from this service.
            </p>
            <button type="button" class="primary" onclick={() => { showNewModal = true; }}>Create first floor plan</button>
          </div>
        </section>
      {:else if mode === 'edit'}
        {#key `${activeEnvelope?.id}:${editorSessionKey}`}
          <FloorPlanEditor
            initialPlan={plan}
            initialLevelId={currentLevel?.id ?? plan.levels[0]?.id ?? null}
            currentRevision={activeEnvelope?.revision ?? null}
            onSave={saveActivePlan}
            onDeletePlan={() => { confirmDelete = true; }}
            onCancel={() => { mode = 'preview'; }}
          />
        {/key}
      {:else}
        <section class="fp-shell card">
          <header class="fp-toolbar">
            <div class="fp-toolbar-group">
              <div class="pill-group">
                <button type="button" class="pill" class:active={scope === 'overview'} onclick={() => { scope = 'overview'; }}>Property overview</button>
                {#each plan.buildings as bld (bld.id)}
                  <button type="button" class="pill" class:active={scope === bld.id} onclick={() => { scope = bld.id; }}>{bld.name}</button>
                {/each}
              </div>
              {#if scope === 'overview' && storyOrdinals.length > 1}
                <div class="fp-divider"></div>
                <div class="pill-group">
                  {#each storyOrdinals as ord (ord)}
                    <button type="button" class="pill" class:active={activeOrdinal === ord} onclick={() => { activeOrdinal = ord; }}>{floorLabel(ord)}</button>
                  {/each}
                </div>
              {:else if scope !== 'overview' && scopedLevels.length > 0}
                <div class="fp-divider"></div>
                <div class="pill-group">
                  {#each scopedLevels as lvl (lvl.id)}
                    <button type="button" class="pill" class:active={currentLevel?.id === lvl.id} onclick={() => { activeLevelId = lvl.id; activeOrdinal = lvl.ordinal; }}>
                      {lvl.name.replace(/^[^—-]+[-—]\s*/, '')}
                      <span class="fp-elev">{lvl.elevation_m >= 0 ? `+${lvl.elevation_m}` : lvl.elevation_m}m</span>
                    </button>
                  {/each}
                </div>
              {/if}
            </div>

            <div class="fp-toolbar-group">
              <label class="fp-toggle"><input type="checkbox" bind:checked={showDimensions} /> Dimensions</label>
              <label class="fp-toggle"><input type="checkbox" bind:checked={showZones} /> Zones</label>
              {#if scope !== 'overview'}
                <label class="fp-toggle"><input type="checkbox" bind:checked={showOnionSkin} /> Below floor</label>
              {/if}
            </div>

            <div class="fp-toolbar-group">
              <button type="button" class="primary fp-btn-sm" onclick={() => { editorSessionKey += 1; mode = 'edit'; }}>Edit in CAD</button>
              <button type="button" class="light fp-btn-sm" onclick={exportJson}>Export JSON</button>
              <button type="button" class="light fp-btn-sm" onclick={exportSvg}>Export SVG</button>
              <button type="button" class="danger fp-btn-sm" onclick={() => { confirmDelete = true; }}>Delete plan</button>
            </div>
          </header>

          <div class="sp-preview-stage">
            <!-- svelte-ignore a11y_click_events_have_key_events -->
            <svg
              bind:this={svgEl}
              class="fp-svg"
              viewBox={`${view.x} ${view.y} ${view.w} ${view.h}`}
              onwheel={handlePreviewWheel}
              onclick={handlePreviewClick}
              onpointerdown={e => {
                if (e.button !== 0) return;
                if ((e.target as Element | null)?.closest('[data-open-building]')) return;
                panState = { startClient: [e.clientX, e.clientY], startView: { x: view.x, y: view.y } };
                (e.currentTarget as Element).setPointerCapture(e.pointerId);
              }}
              onpointermove={e => {
                if (!panState || !svgEl) return;
                const rect = svgEl.getBoundingClientRect();
                const scale = Math.max(view.w / rect.width, view.h / rect.height);
                view = {
                  ...view,
                  x: panState.startView.x - (e.clientX - panState.startClient[0]) * scale,
                  y: panState.startView.y - (e.clientY - panState.startClient[1]) * scale,
                };
              }}
              onpointerup={() => { panState = null; }}
              role="application"
              aria-label={`${plan.name} floor plan`}
            >
              <defs>{@html renderArchitecturalDefs('sp')}</defs>
              <rect x={view.x - 40} y={view.y - 40} width={view.w + 80} height={view.h + 80} fill="#f9f9f5" />
              <rect x={-10} y={-10} width={plan.site.width_m + 30} height={plan.site.height_m + 30} fill="url(#sp-grid-lg)" />
              {@html baseSvg}
            </svg>
            <div class="fp-zoom-controls">
              <button type="button" onclick={() => { view = { x: view.x + view.w * 0.1, y: view.y + view.h * 0.1, w: view.w * 0.8, h: view.h * 0.8 }; }}>+</button>
              <button type="button" onclick={() => { view = { x: view.x - view.w * 0.125, y: view.y - view.h * 0.125, w: view.w * 1.25, h: view.h * 1.25 }; }}>−</button>
              <button type="button" onclick={fitToView}>Fit</button>
            </div>
          </div>
        </section>
      {/if}
    </main>
  </div>

  {#if showNewModal}
    <!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
    <div class="fp-modal-backdrop" role="dialog" aria-modal="true" tabindex="-1" onclick={e => { if (e.target === e.currentTarget) showNewModal = false; }} onkeydown={e => { if (e.key === 'Escape') showNewModal = false; }}>
      <form class="fp-modal" onsubmit={createNewPlan}>
        <header class="fp-modal-head">
          <div>
            <span class="muted">Central siteplan registry</span>
            <h3>Create new floor plan</h3>
          </div>
          <button type="button" class="close" onclick={() => { showNewModal = false; }}>×</button>
        </header>
        <div class="fp-modal-body">
          <div class="fp-grid-2">
            <label>Plan ID (slug)
              <input type="text" class="mono" bind:value={newPlanId} placeholder="home, cabin, office" required />
            </label>
            <label>Display name
              <input type="text" bind:value={newPlanName} placeholder="Home Property" required />
            </label>
          </div>
          <label>Starting template
            <select bind:value={newPlanTemplate}>
              <option value="sample">Sample House + Garage + Garden</option>
              <option value="blank">Blank property lot</option>
              <option value="import">Import file (.json, Sweet Home 3D .sh3d, .dxf, .svg)</option>
            </select>
          </label>
          {#if newPlanTemplate === 'import'}
            {@const importExt = importFile?.name.includes('.') ? importFile.name.split('.').pop()!.toLowerCase() : ''}
            <label>Floor plan file
              <input type="file" accept=".json,.sh3d,.xml,.dxf,.svg,application/json,image/svg+xml" onchange={onImportFile} required />
            </label>
            {#if importExt === 'dxf'}
              <label>DXF drawing unit
                <select bind:value={importUnit} onchange={() => { if (importFile) void parseImportFile(importFile); }}>
                  <option value="m">Meters (m)</option>
                  <option value="cm">Centimeters (cm)</option>
                  <option value="mm">Millimeters (mm)</option>
                  <option value="ft">Feet (ft)</option>
                  <option value="in">Inches (in)</option>
                </select>
              </label>
            {:else if importExt === 'svg'}
              <label>SVG scale (pixels per meter)
                <input type="number" min="1" max="10000" step="1" bind:value={importPxPerMeter} onchange={() => { if (importFile) void parseImportFile(importFile); }} />
              </label>
            {/if}
            {#if importBusy}
              <p class="muted fp-hint">Parsing floor plan file…</p>
            {:else if importStats}
              <div class="notice fp-import-summary">
                Ready to import: <strong>{importStats.levels ?? 1}</strong> floor(s),
                <strong>{importStats.walls ?? 0}</strong> wall(s),
                <strong>{importStats.zones ?? 0}</strong> zone(s),
                <strong>{importStats.fixtures ?? 0}</strong> fixture(s).
              </div>
            {/if}
            {#if importWarnings.length > 0}
              <div class="fp-val-list">
                <ul>{#each importWarnings as w}<li>{w}</li>{/each}</ul>
              </div>
            {/if}
          {/if}
          <label class="fp-toggle">
            <input type="checkbox" bind:checked={newPlanDefault} /> Set as default plan (served at <span class="mono">/api/v1/plan</span>)
          </label>
          <footer class="fp-modal-foot">
            <span></span>
            <div class="fp-modal-actions">
              <button type="button" class="light" onclick={() => { showNewModal = false; }}>Cancel</button>
              <button type="submit" class="primary" disabled={busy}>Create plan</button>
            </div>
          </footer>
        </div>
      </form>
    </div>
  {/if}

  {#if confirmDelete && activeEnvelope}
    <!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
    <div class="fp-modal-backdrop" role="dialog" aria-modal="true" tabindex="-1" onclick={e => { if (e.target === e.currentTarget) confirmDelete = false; }} onkeydown={e => { if (e.key === 'Escape') confirmDelete = false; }}>
      <div class="fp-modal">
        <header class="fp-modal-head">
          <div>
            <span class="muted">Permanent action</span>
            <h3>Delete plan "{activeEnvelope.name}" ({activeEnvelope.id})?</h3>
          </div>
          <button type="button" class="close" onclick={() => { confirmDelete = false; }}>×</button>
        </header>
        <div class="fp-modal-body">
          <p>This deletes the plan and its revision history from the central registry. Consumer apps keep their cached copy until synced.</p>
          <footer class="fp-modal-foot">
            <span></span>
            <div class="fp-modal-actions">
              <button type="button" class="light" onclick={() => { confirmDelete = false; }}>Cancel</button>
              <button type="button" class="danger" onclick={deleteActivePlan} disabled={busy}>Delete plan</button>
            </div>
          </footer>
        </div>
      </div>
    </div>
  {/if}
{/if}
