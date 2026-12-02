import createClient from "openapi-fetch";
import type { components, paths } from "./schema";

export type Schemas = components["schemas"];
export type Job = Schemas["Job"];
export type Run = Schemas["Run"];
export type TargetState = Schemas["TargetStateOut"];
export type Preview = Schemas["Preview"];
export type Outcome = Schemas["Outcome"];

export const client = createClient<paths>({ baseUrl: "" });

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
  return `/api/jobs/${jobId}/log?interleave=true`;
}

/** The log as server-sent events: see `GET /api/jobs/{job_id}/log/stream`. */
export function logStreamUrl(jobId: number): string {
  return `/api/jobs/${jobId}/log/stream`;
}
