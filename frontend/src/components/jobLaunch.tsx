import { Fragment, type ReactNode } from "react";
import { Link } from "./common";
import type { NotifyLink } from "./notify";

/** The active jobs page, as a snackbar action. */
export const ACTIVE_JOBS: NotifyLink = { to: "/jobs?state=active", label: "Active jobs" };

/** Show the new job numbers as links to their logs. */
export function launchToast(outcomes: [target: string, result: string][]):
  | {
      message: ReactNode;
      link?: NotifyLink;
    }
  | undefined {
  const jobs = outcomes.flatMap(([target, result]) => {
    const id = /^queued \(job (\d+)\)$/.exec(result)?.[1];
    return id ? [{ target, id }] : [];
  });
  if (!jobs.length) return undefined;
  if (jobs.length > 3) return { message: `Queued ${jobs.length} jobs`, link: ACTIVE_JOBS };
  return {
    message: (
      <>
        Queued{" "}
        {jobs.map(({ target, id }, i) => (
          <Fragment key={id}>
            {i > 0 && ", "}
            {target} as{" "}
            <Link to={`/jobs/${id}/log`} color="inherit">
              {id}
            </Link>
          </Fragment>
        ))}
      </>
    ),
  };
}
