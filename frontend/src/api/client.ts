import createClient, { type Middleware } from "openapi-fetch";
import type { components, paths } from "./schema";

export type Schemas = components["schemas"];
export type Job = Schemas["Job"];
export type Run = Schemas["Run"];
export type TargetState = Schemas["TargetStateOut"];
export type Preview = Schemas["Preview"];
export type Outcome = Schemas["Outcome"];

/**
 * The visit this page shows: the first part of its URL (`/ue_261126_SFX/runs`),
 * which is also where the visit's API is (`/ue_261126_SFX/api/...`). Null on
 * the server's own pages (the list of visits at `/`). Fixed for the page's
 * life: another visit is another page load.
 */
export const visit: string | null = visitOf(window.location.pathname);

export function visitOf(pathname: string): string | null {
  const first = pathname.split("/")[1];
  return first ? decodeURIComponent(first) : null;
}

/** The URL of this visit's `path`, for what isn't fetched through `client`
 * (images, downloads, event streams, the structure viewers). */
export function apiUrl(path: string): string {
  return visit ? `/${encodeURIComponent(visit)}${path}` : path;
}

/** Where a visit's pages are. Each visit is its own page load. */
export function visitHref(name: string, page = ""): string {
  return `/${encodeURIComponent(name)}/${page}`;
}

/** Sent with every request: with a login, the server refuses changes
 * without it or a JSON body, which a cross-site form can't send. */
export const CSRF_HEADERS = { "X-Pal-Request": "1" };

/** Where to log in, coming back to this page afterwards. */
export function loginUrl(): string {
  const here = window.location.pathname + window.location.search;
  return `/auth/login?next=${encodeURIComponent(here)}`;
}

/** Not logged in (the session ran out): to the login page, and back here after. */
const loginOn401: Middleware = {
  onResponse({ response }) {
    if (response.status === 401) window.location.assign(loginUrl());
    return response;
  },
};

/** This visit's API. */
export const client = createClient<paths>({
  baseUrl: visit ? `/${encodeURIComponent(visit)}` : "",
  headers: CSRF_HEADERS,
});
client.use(loginOn401);

/** The server's own API, over all its visits (`/api/visits`, `/api/me`). */
export const serverClient = createClient<paths>({ baseUrl: "", headers: CSRF_HEADERS });
serverClient.use(loginOn401);

/** An API error, with the server's messages as a list. */
export class ApiError extends Error {
  status: number;
  messages: string[];

  constructor(status: number, messages: string[]) {
    super(messages.join("; ") || `Request failed (${status})`);
    this.status = status;
    this.messages = messages.length ? messages : [this.message];
  }
}

function messagesOf(error: unknown): string[] {
  if (!error || typeof error !== "object") return error ? [String(error)] : [];
  const detail = (error as { detail?: unknown }).detail;
  if (typeof detail === "string") return [detail];
  if (Array.isArray(detail)) {
    return detail.map((d) => {
      if (typeof d === "string") return d;
      // FastAPI validation errors
      const { loc, msg } = d as { loc?: unknown[]; msg?: string };
      const field = (loc ?? []).filter((p) => p !== "body").join(".");
      return field ? `${field}: ${msg}` : String(msg);
    });
  }
  return [JSON.stringify(error)];
}

/** Unwrap an openapi-fetch result: the data, or throw an ApiError. */
export async function call<T>(
  request: Promise<{ data?: T; error?: unknown; response: Response }>,
): Promise<T> {
  const { data, error, response } = await request;
  if (!response.ok || data === undefined) {
    throw new ApiError(response.status, messagesOf(error));
  }
  return data;
}

export function errorMessages(error: unknown): string[] {
  if (error instanceof ApiError) return error.messages;
  if (error instanceof Error) return [error.message];
  return error ? [String(error)] : [];
}

/** The whole log as plain text, with the logs in the job's subdirectories interleaved. */
export function logUrl(jobId: number): string {
  return apiUrl(`/api/jobs/${jobId}/log?interleave=true`);
}

/** The log as server-sent events: see `GET /api/jobs/{job_id}/log/stream`. */
export function logStreamUrl(jobId: number): string {
  return apiUrl(`/api/jobs/${jobId}/log/stream`);
}
