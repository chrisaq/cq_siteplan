import type {Level, Point2D, SitePlan, Wall} from '../../siteplan/schema.ts';
import {distanceM, roundM} from '../../siteplan/geometry.ts';

export function copyStory(plan:SitePlan, source:string, level:Level, uid:(kind:string)=>string) {
  const copy = structuredClone(plan);
  const zones = copy.zones.filter(z => z.level_id === source);
  const ids = new Map(zones.map(z => [z.id,uid('z')]));
  const original = copy.levels.find(l => l.id === source);
  copy.levels.push({...level, footprint:original?.footprint, ceiling_height_m:original ? original.ceiling_height_m : level.ceiling_height_m});
  copy.zones.push(...zones.map(z => ({...z, polygon:structuredClone(z.polygon), id:ids.get(z.id)!,
    parent_id:z.parent_id ? ids.get(z.parent_id) ?? null : null, level_id:level.id})));
  copy.fixtures.push(...copy.fixtures.filter(f => f.level_id === source).map(f => ({
    ...f,id:uid('f'),level_id:level.id,connects_level_id:null
  })));
  copy.walls.push(...copy.walls.filter(w => w.level_id === source).map(w => ({
    ...structuredClone(w),id:uid('w'),level_id:level.id,openings:w.openings.map(op => ({...op,id:uid('op')}))
  })));
  return copy;
}

export function parallelWall(wall:Wall, offset:number, id:string):Wall {
  const length = distanceM(wall.a,wall.b);
  const move = ([x,y]:Point2D):Point2D => [
    roundM(x-offset*(wall.b[1]-wall.a[1])/length,0.001),
    roundM(y+offset*(wall.b[0]-wall.a[0])/length,0.001)
  ];
  return {...wall,id,a:move(wall.a),b:move(wall.b),openings:[]};
}

// Walk directed edges in angular order. Bounded faces have positive signed area.
export function closedRooms(walls:Wall[]):Point2D[][] {
  const neighbors = new Map<string,Point2D[]>();
  const key = (p:Point2D) => p.join(',');
  for (const {a,b} of walls) {
    for (const [start,end] of [[a,b],[b,a]]) {
      const list = neighbors.get(key(start)) ?? [];
      if (!list.some(p => key(p) === key(end))) list.push(end);
      neighbors.set(key(start),list);
    }
  }
  const visited = new Set<string>();
  const faces:Point2D[][] = [];
  for (const {a,b} of walls) {
    for (const [start,next] of [[a,b],[b,a]]) {
      let u=start, v=next, area=0;
      const ring:Point2D[] = [];
      while (!visited.has(key(u)+'/'+key(v))) {
        visited.add(key(u)+'/'+key(v));
        ring.push(u);
        area += u[0]*v[1]-v[0]*u[1];
        const points = neighbors.get(key(v))!;
        const angle = (p:Point2D) => Math.atan2(p[1]-v[1],p[0]-v[0]);
        points.sort((x,y) => angle(x)-angle(y));
        const i = points.findIndex(p => key(p)===key(u));
        [u,v] = [v,points[(i+points.length-1)%points.length]];
      }
      if (area>0.0001 && ring.length<=256 && new Set(ring.map(key)).size===ring.length)
        faces.push(ring.map(p => [...p]));
    }
  }
  return faces;
}
