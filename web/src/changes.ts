import {resolveZonePaths, type SitePlan} from './siteplan/schema.ts';

export function comparePlans(before: SitePlan, after: SitePlan): string {
  const changes: string[] = [];
  for (const key of ['buildings','levels','walls','zones','fixtures'] as const) {
    const old = new Map(before[key].map(x => [x.id, JSON.stringify(x)] as const));
    const added = after[key].filter(x => !old.has(x.id));
    const modified = after[key].filter(x => old.has(x.id) && old.get(x.id) !== JSON.stringify(x));
    const remaining = new Set(after[key].map(x => x.id));
    const removed = before[key].filter(x => !remaining.has(x.id));
    if (added.length || modified.length || removed.length)
      changes.push(`${key} +${added.length} / changed ${modified.length} / removed ${removed.length}`);
    if (key === 'levels') for (const level of removed) changes.push('Removed level ' + level.id);
  }
  const paths = resolveZonePaths(after);
  for (const [id,path] of resolveZonePaths(before)) {
    const next = paths.get(id)?.dotted;
    if (next !== path.dotted) changes.push(path.dotted + ' → ' + (next ?? 'removed'));
  }
  if (before.name !== after.name || JSON.stringify(before.site) !== JSON.stringify(after.site)) changes.push('Property settings changed');
  return changes.join('\n') || 'No geometry changes';
}
