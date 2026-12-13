/** Physical measurements for consumers. Every route vertex is level-local. */
import {distanceM,localToSite,pointInPolygon,polygonAreaM2} from './geometry.ts';
import {effectiveLevelFootprint,type Point2D,type SitePlan} from './schema.ts';

export type RouteVertex = { level_id:string; x_m:number; y_m:number; z_m?:number };

export function routeLengthM(plan:SitePlan, route:RouteVertex[]):number {
  const levels = new Map(plan.levels.map(l => [l.id,l]));
  const buildings = new Map(plan.buildings.map(b => [b.id,b]));
  let length = 0;
  let previous: number[] | undefined;
  for (const v of route) {
    const level = levels.get(v.level_id);
    if (!level) throw new Error('Unknown route level ' + v.level_id);
    const building = level.building_id ? buildings.get(level.building_id) : null;
    const p:Point2D = [v.x_m,v.y_m];
    const [x,y] = building ? localToSite(p,building) : p;
    const z = level.elevation_m + (v.z_m ?? 0);
    if (![x,y,z].every(Number.isFinite)) throw new Error('Invalid route vertex');
    if (previous) length += Math.hypot(x-previous[0],y-previous[1],z-previous[2]);
    previous = [x,y,z];
  }
  return length;
}

/** Probe either side of an opening. Keep overlapping zones in both lists.
 * Compass angles assume north_deg is clockwise from the top of the site drawing.
 * Report a window bearing only where the footprint establishes an outside edge.
 */
export function openingContext(plan:SitePlan, levelId:string) {
  const level = plan.levels.find(l => l.id===levelId);
  if (!level) throw new Error('Unknown level ' + levelId);
  const building = plan.buildings.find(b => b.id===level.building_id);
  const footprint = effectiveLevelFootprint(level,building);
  const zones = plan.zones.filter(z => z.level_id===levelId);
  const inside = (point:Point2D) => zones.filter(z => pointInPolygon(point,z.polygon)).map(z => z.id);
  return plan.walls.filter(w => w.level_id===levelId).flatMap(w => {
    const length = distanceM(w.a,w.b);
    const dx = (w.b[0]-w.a[0])/length;
    const dy = (w.b[1]-w.a[1])/length;
    const margin = w.thickness_m/2+0.01;
    return w.openings.map(op => {
      const d = op.offset_m+op.width_m/2;
      const x = w.a[0]+dx*d, y = w.a[1]+dy*d;
      const left:Point2D = [x+dy*margin,y-dx*margin];
      const right:Point2D = [x-dy*margin,y+dx*margin];
      let bearing:number|null = null;
      if (op.kind==='window' && footprint && pointInPolygon(left,footprint)!==pointInPolygon(right,footprint)) {
        const flip = pointInPolygon(left,footprint) ? 180 : 0;
        bearing = (Math.atan2(dy,dx)*180/Math.PI+flip+(building?.rotation_deg ?? 0)-plan.site.north_deg+1080)%360;
      }
      return {wall_id:w.id,opening_id:op.id,kind:op.kind,center:[x,y] as Point2D,
        left_zones:inside(left),right_zones:inside(right),outward_deg:bearing};
    });
  });
}

export function zoneVolumes(plan:SitePlan) {
  const levels = new Map(plan.levels.map(l => [l.id,l]));
  return plan.zones.map(zone => {
    const height = levels.get(zone.level_id)?.ceiling_height_m;
    const area = polygonAreaM2(zone.polygon);
    return {zone_id:zone.id,area_m2:area,volume_m3:height==null ? null : area*height};
  });
}
