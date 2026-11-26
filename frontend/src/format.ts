/** Small formatting helpers shared by the pages. */

export function fmtTime(value: number | null | undefined): string {
  if (!value) return "";
  const d = new Date(value * 1000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return (
    `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ` +
    `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
  );
}

export function ago(value: number | null | undefined, now = Date.now() / 1000): string {
  if (!value) return "";
  const seconds = Math.max(0, Math.round(now - value));
  if (seconds < 90) return `${seconds}s ago`;
  if (seconds < 5400) return `${Math.floor(seconds / 60)}m ago`;
  return `${Math.floor(seconds / 3600)}h ago`;
}

/** Runs as compact ranges, e.g. [1, 2, 3, 7] -> "1-3, 7" (the server's own syntax). */
export function compressRuns(runs: Iterable<number>): string {
  const sorted = [...new Set(runs)].sort((a, b) => a - b);
  const parts: string[] = [];
  let i = 0;
  while (i < sorted.length) {
    let j = i;
    while (j + 1 < sorted.length && sorted[j + 1] === sorted[j] + 1) j++;
    parts.push(j > i ? `${sorted[i]}-${sorted[j]}` : `${sorted[i]}`);
    i = j + 1;
  }
  return parts.join(", ");
}

export function fixed(value: unknown, digits: number): string {
  return typeof value === "number" ? value.toFixed(digits) : "";
}

export function plural(n: number, word: string, many = `${word}s`): string {
  return `${n} ${n === 1 ? word : many}`;
}

export function splitList(text: string): string[] {
  return text
    .split(",")
    .map((t) => t.trim())
    .filter(Boolean);
}

/** The tag a pill is about, without any leading "-". */
export const bare = (tag: string) => tag.replace(/^-+/, "");

/** A pill reading "-name" removes that tag (see TagsInput). */
export const isRemoval = (tag: string) => tag.startsWith("-") && bare(tag) !== "";
