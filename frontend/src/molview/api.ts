/** Where the API of the visit a viewer was opened from is: its pages pass
 * `?visit=NAME`. These pages are at the top of the server, so they can't
 * tell the visit from their own URL as the app does (api/client.ts). */
export function apiBase(): string {
  const visit = new URLSearchParams(location.search).get("visit");
  return visit ? `/${encodeURIComponent(visit)}/api` : "/api";
}
