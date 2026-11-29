import type { Outcome } from "../api/client";
import type { NotifyLink } from "./notify";

/** The active jobs page, as a snackbar action. */
export const ACTIVE_JOBS: NotifyLink = { to: "/jobs?state=active", label: "Active jobs" };

/** The targets of an outcome whose result means a new job was queued. */
export function launched(outcome: Outcome): string[] {
  return Object.entries(outcome.outcome)
    .filter(([, result]) => result.startsWith("queued"))
    .map(([target]) => target);
}

/** A snackbar for a job-launching action's outcome: which jobs were queued,
 * plus a link to the active jobs page (omitted when nothing was queued). */
export function launchToast(outcome: Outcome): {
  message: string;
  link?: NotifyLink;
} {
  const jobs = launched(outcome);
  if (!jobs.length) return { message: "Nothing to do." };
  const message = jobs.length <= 3 ? `Queued ${jobs.join(", ")}` : `Queued ${jobs.length} jobs`;
  return { message, link: ACTIVE_JOBS };
}
