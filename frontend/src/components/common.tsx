import LogIcon from "@mui/icons-material/ArticleOutlined";
import CancelIcon from "@mui/icons-material/CancelOutlined";
import Alert from "@mui/material/Alert";
import Box from "@mui/material/Box";
import Chip, { type ChipProps } from "@mui/material/Chip";
import CircularProgress from "@mui/material/CircularProgress";
import IconButton from "@mui/material/IconButton";
import MuiLink, { type LinkProps as MuiLinkProps } from "@mui/material/Link";
import Tooltip from "@mui/material/Tooltip";
import Typography from "@mui/material/Typography";
import { alpha, type SxProps, type Theme } from "@mui/material/styles";
import { useMutation, useQueryClient, type UseQueryResult } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { Link as RouterLink, useMatch } from "react-router";
import { call, client, errorMessages, type Job } from "../api/client";
import { useCanEdit } from "../api/queries";
import { ago } from "../format";
import { useNotify } from "./notify";
import { usePageTitle } from "../title";

/** An in-app link styled like MUI's. */
export function Link({ to, ...props }: { to: string } & Omit<MuiLinkProps, "href">) {
  return <MuiLink component={RouterLink} to={to} {...props} />;
}

export function JobIdLink({
  jobId,
  ...props
}: { jobId: number | string } & Omit<MuiLinkProps, "href" | "children">) {
  const current = useMatch("/jobs/:id/log");
  if (current?.params.id === String(jobId)) return <>{jobId}</>;
  return (
    <Link to={`/jobs/${jobId}/log`} {...props}>
      {jobId}
    </Link>
  );
}

/** Link explicit job references in status text supplied by the server. */
export function JobText({ text, onFollow }: { text: string | null; onFollow?: () => void }) {
  if (text === null) return null;
  const parts = text.split(/(\bjob\s+)(\d+\b(?!\.\d))/gi);
  return parts.map((part, i) =>
    i % 3 === 2 ? <JobIdLink key={i} jobId={part} onClick={onFollow} color="inherit" /> : part,
  );
}

/** States a job can be cancelled in. */
// eslint-disable-next-line react-refresh/only-export-components
export const ACTIVE_JOB_STATES = ["queued", "submitted", "running", "held"];

/** Cancel a job: shown only while it is active. */
export function CancelJobButton({ jobId, state }: { jobId: number; state: string }) {
  const canEdit = useCanEdit();
  const queryClient = useQueryClient();
  const notify = useNotify();
  const cancel = useMutation({
    mutationFn: () =>
      call(client.POST("/api/jobs/{job_id}/cancel", { params: { path: { job_id: jobId } } })),
    onSuccess: () => {
      notify(
        <>
          Job <JobIdLink jobId={jobId} color="inherit" /> cancelled
        </>,
      );
      return queryClient.invalidateQueries();
    },
    onError: (e) =>
      notify(
        <>
          Couldn&apos;t cancel job <JobIdLink jobId={jobId} color="inherit" />:{" "}
          {errorMessages(e).join("; ")}
        </>,
        "error",
      ),
  });
  if (!ACTIVE_JOB_STATES.includes(state) || !canEdit) return null;
  return (
    <Tooltip title="Cancel">
      <IconButton
        size="small"
        aria-label="Cancel"
        disabled={cancel.isPending}
        onClick={() => cancel.mutate()}
      >
        <CancelIcon fontSize="small" />
      </IconButton>
    </Tooltip>
  );
}

/** The job's log page, which follows the log live while the job runs. */
export function LogLink({ jobId }: { jobId: number }) {
  return (
    <Tooltip title="Log">
      <IconButton
        size="small"
        aria-label="Log"
        component={RouterLink}
        to={`/jobs/${jobId}/log`}
        target="_blank"
        rel="noreferrer"
      >
        <LogIcon fontSize="small" />
      </IconButton>
    </Tooltip>
  );
}

/** A target such as `run:12`, linked to the run page when it is a run. */
export function TargetLink({ target }: { target: string }) {
  return target.startsWith("run:") ? (
    <Link to={`/runs/${target.slice(4).split("@")[0]}`}>{target}</Link>
  ) : (
    <>{target}</>
  );
}

/** Dataset names, each linked to its page; a dash if there are none. */
export function DatasetLinks({ names }: { names: string[] | undefined }) {
  if (!names?.length) return <Muted>—</Muted>;
  return (
    <>
      {names.map((name, i) => (
        <span key={name}>
          {i > 0 && ", "}
          <Link to={`/datasets/${encodeURIComponent(name)}`}>{name}</Link>
        </span>
      ))}
    </>
  );
}

const COLOURS: Record<string, ChipProps["color"]> = {
  done: "success",
  current: "success",
  ready: "success",
  suggested: "success",
  confirmed: "success",
  complete: "success",
  failed: "error",
  unresolvable: "error",
  bad: "error",
  blocked: "error",
  none: "error",
  stale: "warning",
  "partially stale": "warning",
  held: "warning",
  suspect: "warning",
  arriving: "warning",
  mixed: "warning",
  uncertain: "warning",
  incomplete: "warning",
  running: "info",
  submitted: "info",
  queued: "info",
};

/** A job's state as a chip; a running job that has gone quiet (Job.suspect)
 * shows as "running · quiet 2h", in the warning colour. */
export function JobStateChip({ job }: { job: Job }) {
  if (!job.suspect) return <StateChip state={job.state} />;
  return (
    <StateChip
      state="suspect"
      label={`${job.state} · quiet ${ago(job.last_output).replace(/ ago$/, "")}`}
      title="No log output for over an hour: its workers may have died. Check the log."
    />
  );
}

/** Highlights a suspect job's row in a table. */
// eslint-disable-next-line react-refresh/only-export-components
export const SUSPECT_ROW_SX: SxProps<Theme> = {
  bgcolor: (theme) => alpha(theme.palette.warning.main, 0.16),
};

/** A job/target state as a coloured chip; `label` defaults to the state. */
export function StateChip({
  state,
  label,
  ...props
}: {
  state: string;
  label?: ReactNode;
} & Pick<ChipProps, "title" | "onClick" | "aria-haspopup" | "aria-expanded">) {
  return (
    <Chip
      color={COLOURS[state] ?? "default"}
      label={label ?? state}
      sx={{ verticalAlign: "baseline" }}
      {...props}
    />
  );
}

/** `wide`: the subtitle may use the whole width (it is kept to a readable
 * line length otherwise), breaking a long path only where it must. */
export function PageTitle({
  children,
  sub,
  wide = false,
}: {
  children: ReactNode;
  sub?: ReactNode;
  wide?: boolean;
}) {
  usePageTitle(children);
  return (
    <Box sx={{ mb: 2 }}>
      <Typography variant="h1" sx={{ mb: sub ? 0.5 : 0 }}>
        {children}
      </Typography>
      {sub && (
        <Typography
          color="text.secondary"
          sx={wide ? { overflowWrap: "anywhere" } : { maxWidth: "80ch" }}
        >
          {sub}
        </Typography>
      )}
    </Box>
  );
}

export function SectionTitle({
  children,
  right,
}: {
  children: ReactNode;
  /** A button, say, on the right, on the same line */
  right?: ReactNode;
}) {
  if (right == null)
    return (
      <Typography variant="h2" sx={{ mt: 3, mb: 1 }}>
        {children}
      </Typography>
    );
  return (
    <Box sx={{ mt: 3, mb: 1, display: "flex", alignItems: "center", gap: 1 }}>
      <Typography variant="h2" sx={{ m: 0 }}>
        {children}
      </Typography>
      <Box sx={{ flexGrow: 1 }} />
      {right}
    </Box>
  );
}

export function Muted({ children }: { children: ReactNode }) {
  return (
    <Typography component="span" color="text.secondary" sx={{ fontSize: "inherit" }}>
      {children}
    </Typography>
  );
}

export function ErrorAlert({ error, title }: { error: unknown; title?: string }) {
  const messages = errorMessages(error);
  if (!messages.length) return null;
  return (
    <Alert severity="error" sx={{ mb: 2 }}>
      {title && <b>{title} </b>}
      {messages.length === 1 ? (
        messages[0]
      ) : (
        <Box component="ul" sx={{ m: 0, pl: 2 }}>
          {messages.map((m) => (
            <li key={m}>{m}</li>
          ))}
        </Box>
      )}
    </Alert>
  );
}

/** Render a query's data, or its loading/error state. */
export function Loaded<T>({
  query,
  children,
}: {
  query: UseQueryResult<T>;
  children: (data: T) => ReactNode;
}) {
  if (query.data !== undefined) {
    return (
      <>
        {query.isError && <ErrorAlert error={query.error} title="Not refreshed:" />}
        {children(query.data)}
      </>
    );
  }
  if (query.isError) return <ErrorAlert error={query.error} />;
  return <CircularProgress size={24} />;
}

export function Mono({ children }: { children: ReactNode }) {
  return (
    <Box
      component="pre"
      sx={{
        fontFamily: "monospace",
        fontSize: 12,
        bgcolor: "action.hover",
        p: 1.25,
        borderRadius: 1,
        overflowX: "auto",
        m: 0,
      }}
    >
      {children}
    </Box>
  );
}
