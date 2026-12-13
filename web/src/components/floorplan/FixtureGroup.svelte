<script lang="ts">
  import type {Fixture} from '../../siteplan/schema.ts';
  import {roundM} from '../../siteplan/geometry.ts';

  let {fixtures, apply}: {fixtures:Fixture[]; apply:(items:Fixture[],copy:boolean)=>void} = $props();
  let selected = $state<string[]>([]);
  let dx = $state(0.5);
  let dy = $state(0);
  const items = $derived(fixtures.filter(f => selected.includes(f.id)));
  function arrange(axis:'x_m'|'y_m', distribute:boolean) {
    const size = axis === 'x_m' ? 'width_m' : 'height_m';
    const center = (f:Fixture) => f[axis] + f[size]/2;
    const ordered = [...items].sort((a,b) => center(a)-center(b));
    const base = center(ordered[0]);
    const step = distribute ? (center(ordered.at(-1)!)-base)/(items.length-1) : 0;
    apply(ordered.map((f,i) => ({...f,[axis]:roundM(base+step*i-f[size]/2)})),false);
  }
  function translate(copy:boolean) {
    apply(items.map(f => ({...f,x_m:roundM(f.x_m+dx),y_m:roundM(f.y_m+dy)})),copy);
  }
</script>
{#if fixtures.length}
  <details>
    <summary>Arrange fixtures ({items.length})</summary>
    <div class="choices">
      {#each fixtures as f (f.id)}
        <label><input type="checkbox" bind:group={selected} value={f.id} /> {f.label || f.kind} · {f.x_m}, {f.y_m}</label>
      {/each}
    </div>
    <div class="fp-grid-2">
      <label>ΔX (m)<input type="number" step="0.01" bind:value={dx} /></label>
      <label>ΔY (m)<input type="number" step="0.01" bind:value={dy} /></label>
    </div>
    <div class="buttons">
      <button class="light fp-btn-xs" disabled={!items.length || !Number.isFinite(dx+dy)} onclick={() => translate(false)}>Move</button>
      <button class="light fp-btn-xs" disabled={!items.length || !Number.isFinite(dx+dy)} onclick={() => translate(true)}>Copy</button>
      {#each ['x_m','y_m'] as axis}
        <button class="light fp-btn-xs" disabled={items.length<2} onclick={() => arrange(axis as 'x_m'|'y_m',false)}>Align {axis[0].toUpperCase()}</button>
        <button class="light fp-btn-xs" disabled={items.length<3} onclick={() => arrange(axis as 'x_m'|'y_m',true)}>Space {axis[0].toUpperCase()}</button>
      {/each}
    </div>
  </details>
{/if}
<style>
  summary {cursor:pointer;font-weight:600}
  .choices {max-height:160px;overflow:auto;margin:8px 0}
  .choices label {display:flex;flex-direction:row;align-items:center;gap:5px}
  .buttons {display:grid;grid-template-columns:1fr 1fr;gap:6px;margin:8px 0}
</style>
