import { type SampleLabel } from "../api/samples";
/**
 * Folding consecutive runs that look alike into one row of the Runs table.
 * src/pal/fold.py mirrors this for the server (characterise.max_per_group):
 * keep the two in step.
 */

/**
 * What a run must share with its neighbours to fold with them: its chip, if it
 * has one; otherwise everything else about it.
 */
export interface Foldable {
  run: number;
  sample?: string | null;
  chip?: string | null;
  tags: string[];
  confirmed_at?: number | null;
  bad: boolean;
  mark?: string | null;
  ready_at?: number | null;
  detectors: Record<string, number>;
}

export function foldKey(r: Foldable): string {
  if (r.chip) return JSON.stringify(["chip", r.chip]);
  return JSON.stringify([
    r.sample ?? null,
    r.chip ?? null,
    [...r.tags].sort(),
    r.confirmed_at != null,
    r.bad,
    r.mark ?? null,
    r.ready_at != null,
    Object.entries(r.detectors).sort(),
  ]);
}

/**
 * Runs, in the order given, cut into blocks of neighbours with consecutive
 * numbers (either direction) and the same `key`. A gap in the numbers always
 * starts a new block, so a block is exactly the range its ends name.
 */
export function foldRuns<T extends { run: number }>(rows: T[], key: (r: T) => string): T[][] {
  const out: T[][] = [];
  let block: T[] = [];
  let blockKey = "";
  for (const r of rows) {
    const k = key(r);
    const prev = block[block.length - 1];
    if (prev && k === blockKey && Math.abs(r.run - prev.run) === 1) {
      block.push(r);
    } else {
      if (block.length) out.push(block);
      block = [r];
      blockKey = k;
    }
  }
  if (block.length) out.push(block);
  return out;
}

/** A block's id in the table: by its lowest run, which stays put as new runs join. */
export function groupId(runs: { run: number }[]): string {
  return `g:${Math.min(...runs.map((r) => r.run))}`;
}

/** The distinct values, in order of first appearance. */
export function distinct<T>(values: T[]): T[] {
  return [...new Set(values)];
}

/** The sum of the numbers, or null if there are none. */
export function sum(values: (number | null | undefined)[]): number | null {
  const numbers = values.filter((v): v is number => typeof v === "number");
  return numbers.length ? numbers.reduce((a, b) => a + b, 0) : null;
}

/** How many of each value, most common first: [["done", 130], ["failed", 3]]. */
export function counts(values: string[]): [string, number][] {
  const m = new Map<string, number>();
  for (const v of values) m.set(v, (m.get(v) ?? 0) + 1);
  return [...m].sort((a, b) => b[1] - a[1]);
}

/** A fold group as the server sends it (fold.py), for pages that list only some runs. */
export interface RunGroup {
  first: number;
  last: number;
  chip: string | null;
  sample: string | null;
  tags: string[];
}

export function groupLabel(g: RunGroup, sampleLabel: SampleLabel): string {
  const what = g.chip ? `chip ${g.chip}` : sampleLabel(g.sample) || g.tags.join(", ");
  const runs = g.first === g.last ? `Run ${g.first}` : `Runs ${g.first}–${g.last}`;
  return what ? `${runs} · ${what}` : runs;
}

/**
 * Rows in the order given, consecutive ones in the same fold group gathered
 * together. `runOf` gives a row's run, or null for one that isn't a run's.
 */
export function groupRows<T>(
  rows: T[],
  runOf: (row: T) => number | null,
  groups: RunGroup[],
): { group: RunGroup | null; rows: T[] }[] {
  const out: { group: RunGroup | null; rows: T[] }[] = [];
  for (const row of rows) {
    const run = runOf(row);
    const group =
      run == null ? null : (groups.find((g) => g.first <= run && run <= g.last) ?? null);
    const last = out[out.length - 1];
    if (group && last?.group === group) last.rows.push(row);
    else out.push({ group, rows: [row] });
  }
  return out;
}

/** The one value all of `values` share, else undefined. */
export function common<T>(values: T[]): T | undefined {
  return values.length && values.every((v) => v === values[0]) ? values[0] : undefined;
}
