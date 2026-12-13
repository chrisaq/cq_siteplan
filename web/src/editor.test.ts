import {it} from 'node:test';
import assert from 'node:assert/strict';
import {createBlankSitePlan,createSampleSitePlan,validateSitePlan} from './siteplan/schema.ts';
import {copyStory,parallelWall,closedRooms} from './components/floorplan/operations.ts';
import {comparePlans} from './changes.ts';

it('recognizes connected loops and offsets parallel walls', () => {
  const p = createBlankSitePlan();
  assert.equal(closedRooms(p.walls).length,1);
  assert.equal(closedRooms(p.walls.slice(1)).length,0);
  assert.deepEqual(parallelWall(p.walls[0],1,'offset').a,[0,1]);
});
it('copies a story with fresh references and independent geometry', () => {
  const p = createSampleSitePlan();
  let i = 0;
  const copy = copyStory(p,p.levels[1].id,{...p.levels[1],ordinal:2,id:'upper',path_prefix:['House','3rd']},kind => kind + i++);
  assert.deepEqual(validateSitePlan(copy),[]);
  const added = copy.walls.find(w => w.level_id==='upper')!;
  assert.ok(added);
  assert.match(comparePlans(p,copy),/levels \+1/);
});
it('rejects ambiguous levels, openings and crossed polygons', () => {
  const p = createSampleSitePlan();
  p.levels[2].ordinal = 0;
  p.zones[0].polygon = [[0,0],[4,3],[0,3],[2,0]];
  const w = p.walls.find(w => w.openings.length)!;
  w.openings.push({...w.openings[0],id:'another'});
  const errors = validateSitePlan(p).join(' ');
  for (const pattern of [/intersects itself/, /Overlapping openings/, /Duplicate floor/]) assert.match(errors,pattern);
});

import {readFileSync} from 'node:fs';
it('validates portable v1 cases', () => {
  const examples = JSON.parse(readFileSync(new URL('../../contracts/examples.json', import.meta.url),'utf8'));
  for (const c of examples) assert.equal(validateSitePlan(c.plan).length===0,c.valid,c.name);
});

import {History} from './components/floorplan/history.ts';
it('undoes grouped movements and deletion and clears redo on a new branch', () => {
  const h = new History();
  const p = createBlankSitePlan();
  const initial = structuredClone(p);
  h.begin(structuredClone(p));
  p.walls[0].a[0] = 0.4;
  p.walls[0].a[0] = 1;
  const moved = structuredClone(p);
  h.begin(structuredClone(p));
  p.walls.splice(1,2);
  p.site.grid_m = 1;
  const result = h.step(p)!;
  assert.deepEqual(result,moved);
  assert.deepEqual(h.step(result),initial);
  assert.deepEqual(h.step(initial,true),moved);
  assert.deepEqual(h.step(moved,true),p);
  h.step(p);
  h.begin(moved);
  assert.equal(h.canRedo,false);
});

import {routeLengthM,openingContext,zoneVolumes} from './siteplan/spatial.ts';
it('measures risers and room volume and resolves a rotated exterior window', () => {
  const p = createBlankSitePlan();
  const ground = p.levels[1];
  p.levels.push({...ground,id:'upper',ordinal:1,elevation_m:3});
  p.buildings[0].rotation_deg = 90;
  p.site.north_deg = 15;
  p.walls[0].openings.push({id:'win',offset_m:1,width_m:1,kind:'window',swing:'none'});
  p.zones.push({level_id:ground.id,id:'room',name:'Room',slug:'room',kind:'custom',parent_id:null,polygon:[[0,0],[2,0],[2,2],[0,2]]});
  assert.equal(zoneVolumes(p).find(z => z.zone_id === 'room')?.volume_m3,9.6);
  const window = openingContext(p,ground.id)[0];
  assert.equal(window.outward_deg,75);
  assert.deepEqual(window.right_zones,['room']);
  assert.equal(routeLengthM(p,[{level_id:ground.id,x_m:1,y_m:2},{level_id:'upper',x_m:1,y_m:2}]),3);
});
