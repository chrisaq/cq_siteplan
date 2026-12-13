<script lang="ts">
  import {effectiveLevelFootprint, resolveZonePaths, type Point2D, type SitePlan} from '../siteplan/schema.ts';
  import {distanceM, polygonAreaM2} from '../siteplan/geometry.ts';

  let {plan}: {plan: SitePlan} = $props();
  const paths = $derived(resolveZonePaths(plan));
  function measures(points: Point2D[], height?: number | null) {
    const area = polygonAreaM2(points);
    const perimeter = points.reduce((n,p,i) => n + distanceM(p,points[(i+1)%points.length]),0);
    return [area.toFixed(2),perimeter.toFixed(2),height ? (area*height).toFixed(2) : '—'];
  }
</script>

<details class="card">
  <summary>Area, perimeter and volume</summary>
  <p class="muted">Floor totals use the footprint. Zones may overlap. Volume assumes a uniform ceiling.</p>
  <table>
    <thead><tr><th>Floor or zone</th><th>Area (m²)</th><th>Perimeter (m)</th><th>Volume (m³)</th></tr></thead>
    <tbody>
      {#each plan.levels as level}
        {@const footprint = effectiveLevelFootprint(level,plan.buildings.find(b => b.id === level.building_id))}
        {#if footprint}
          <tr><th>{level.name}</th>{#each measures(footprint,level.ceiling_height_m) as m}<td>{m}</td>{/each}</tr>
        {/if}
        {#each plan.zones.filter(z => z.level_id === level.id) as zone}
          <tr><td>{paths.get(zone.id)?.dotted}</td>{#each measures(zone.polygon,level.ceiling_height_m) as m}<td>{m}</td>{/each}</tr>
        {/each}
      {/each}
    </tbody>
  </table>
</details>

<style>
  details { margin-top: 12px; padding: 12px; overflow:auto; }
  summary { cursor:pointer; font-weight:600; }
  p { margin:10px 0; }
  table { border-collapse:collapse; font-variant-numeric:tabular-nums; width:100%; }
  th,td { padding:6px; border-bottom:1px solid var(--border); text-align:right; }
  th:first-child,td:first-child { text-align:left; }
</style>
