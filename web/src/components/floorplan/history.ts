import type {SitePlan} from '../../siteplan/schema.ts';

type Edit = (plan:SitePlan) => void;

// Store only changed ranges. Replay against the adjacent plan in history.
function replaceRange<T>(before:T[], after:T[]) {
  const same = (x:T,y:T) => JSON.stringify(x) === JSON.stringify(y);
  let start = 0;
  const limit = Math.min(before.length,after.length);
  while (start<limit && same(before[start],after[start])) start++;
  if (start===before.length && start===after.length) return null;
  let tail = 0;
  while (tail<limit-start && same(before[before.length-tail-1],after[after.length-tail-1])) tail++;
  return splice(start,before.length-start-tail,after.slice(start,after.length-tail));
}

function splice<T>(start:number,count:number,items:T[]) {
  return (target:T[]) => { target.splice(start,count,...items); };
}

export function change(from:SitePlan,to:SitePlan):Edit {
  const edits:Edit[] = [];
  const {site,name} = to;
  if (from.name !== name) edits.push(p => { p.name = name; });
  if (JSON.stringify(from.site)!==JSON.stringify(site)) edits.push(p => { p.site = site; });
  for (const key of ['buildings','levels','walls','zones','fixtures'] as const) {
    const apply = replaceRange<unknown>(from[key],to[key]);
    if (apply) edits.push(p => apply(p[key]));
  }
  return p => edits.forEach(edit => edit(p));
}

export class History {
  private pending?:SitePlan;
  private back:Edit[] = [];
  private forward:Edit[] = [];

  // A drag has one starting state and can produce many pointer moves.
  private finish(now:SitePlan) {
    if (this.pending) this.back.push(change(now,this.pending));
    this.pending = undefined;
  }
  begin(now:SitePlan) {
    this.finish(now);
    this.pending = now;
    this.back = this.back.slice(-39);
    this.forward = [];
  }
  step(now:SitePlan, redo=false) {
    this.finish(now);
    const apply = (redo ? this.forward : this.back).pop();
    if (!apply) return;
    const result = structuredClone(now);
    apply(result);
    (redo ? this.back : this.forward).push(change(result,now));
    return result;
  }
  get canUndo() { return Boolean(this.pending || this.back.length); }
  get canRedo() { return Boolean(this.forward.length); }
}
