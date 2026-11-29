import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import MuiLink from "@mui/material/Link";
import Paper from "@mui/material/Paper";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { memo, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useParams } from "react-router";
import { call, client, logStreamUrl, logUrl, type Job } from "../api/client";
import { AnsiSpans } from "../components/ansi";
import { parseAnsiTexts } from "../components/ansiParse";
import {
  ACTIVE_JOB_STATES,
  DatasetLinks,
  ErrorAlert,
  JobIdLink,
  JobText,
  JobStateChip,
  Link,
  Muted,
  PageTitle,
  StateChip,
  TargetLink,
} from "../components/common";
import { XesSpectra } from "../components/XesSpectra";
import { RefinedGeometry } from "../components/RefinedGeometry";
import { compressRuns, fmtTime, plural } from "../format";

// Keep the page responsive on a huge log: only the end is kept
const MAX_CHARS = 2_000_000;
// Within this many pixels of the bottom counts as "at the bottom"
const BOTTOM_SLACK = 40;

type Status = "connecting" | "following" | "reconnecting" | "finished";
type JobState = { state: string; exit_code: number | null };

// A piece of the log and when it arrived (null: already there when the page
// connected). Each piece starts at the beginning of a line.
type Chunk = { at: Date | null; text: string };

// What came before the first chunk shown: lines null if the server didn't
// count them
type Before = { lines: number | null; bytes: number };
type Log = { before: Before; chunks: Chunk[] };

const NOTHING_BEFORE: Before = { lines: 0, bytes: 0 };
const encoder = new TextEncoder();

/** Drop chunks (and lines) from the top past MAX_CHARS, counting them in `before`. */
function trim(log: Log): Log {
  let total = 0;
  for (const c of log.chunks) total += c.text.length;
  if (total <= MAX_CHARS) return log;
  const out = [...log.chunks];
  let dropped = "";
  while (out.length > 1 && total - out[0].text.length > MAX_CHARS) {
    const first = out.shift()!;
    dropped += first.text;
    total -= first.text.length;
  }
  const first = out[0];
  if (total > MAX_CHARS) {
    const cut = first.text.indexOf("\n", total - MAX_CHARS);
    const keep = cut < 0 ? first.text.length : cut + 1;
    dropped += first.text.slice(0, keep);
    out[0] = { ...first, text: first.text.slice(keep) };
  }
  const { lines, bytes } = log.before;
  return {
    before: {
      lines: lines === null ? null : lines + (dropped.match(/\n/g)?.length ?? 0),
      bytes: bytes + encoder.encode(dropped).length,
    },
    chunks: out,
  };
}

function fmtBytes(n: number): string {
  if (n < 1024) return `${n} bytes`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

function beforeText({ lines, bytes }: Before): string {
  const what =
    lines === null ? fmtBytes(bytes) : `${lines.toLocaleString()} lines (${fmtBytes(bytes)})`;
  return `[... ${what} before this not shown: plain text has the whole log ...]`;
}

/** Add new output, continuing an unfinished last line in its own chunk. */
function append(log: Log, more: string, at: Date): Log {
  const out = [...log.chunks];
  const last = out[out.length - 1];
  if (last && last.text && !last.text.endsWith("\n")) {
    const nl = more.indexOf("\n");
    const head = nl < 0 ? more : more.slice(0, nl + 1);
    out[out.length - 1] = { ...last, text: last.text + head };
    more = more.slice(head.length);
  }
  if (more) out.push({ at, text: more });
  return trim({ before: log.before, chunks: out });
}

const timeFormat = new Intl.DateTimeFormat(undefined, {
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

// The time run.sh puts at the start of every line (jobs.LINE_TIME_FORMAT)
const STAMP = /^(\d{4}-\d\d-\d\dT(\d\d:\d\d:\d\d)) /;

// Lines shown together under one time: those printed in the same second,
// by the job's own timestamps, else (older logs) a chunk as it arrived
type Row = { time: string | null; title?: string; stamp?: string; text: string };

function toRows(chunks: Chunk[]): Row[] {
  const rows: Row[] = [];
  for (const c of chunks) {
    const first = rows.length; // this chunk's rows start here
    for (const line of c.text.split(/(?<=\n)/)) {
      const m = STAMP.exec(line);
      const last = rows[rows.length - 1];
      if (m) {
        const text = line.slice(m[0].length);
        if (last?.stamp === m[1]) last.text += text;
        else rows.push({ time: m[2], title: `printed ${m[1]}`, stamp: m[1], text });
      } else if (rows.length > first) {
        last.text += line;
      } else {
        rows.push({
          time: c.at && timeFormat.format(c.at),
          title: c.at ? `arrived ${c.at.toLocaleString()}` : undefined,
          text: line,
        });
      }
    }
  }
  return rows;
}

/** Follow a job's log over server-sent events. */
function useLogStream(jobId: number) {
  const [log, setLog] = useState<Log>({ before: NOTHING_BEFORE, chunks: [] });
  const [state, setState] = useState<JobState | null>(null);
  const [status, setStatus] = useState<Status>("connecting");
  useEffect(() => {
    const source = new EventSource(logStreamUrl(jobId));
    const data = (e: Event) => JSON.parse((e as MessageEvent<string>).data) as unknown;
    source.addEventListener("reset", (e) => {
      const tail = data(e) as { text: string; skipped_bytes: number; skipped_lines: number | null };
      setLog(
        trim({
          before: { lines: tail.skipped_lines, bytes: tail.skipped_bytes },
          chunks: [{ at: null, text: tail.text }],
        }),
      );
      setStatus("following");
    });
    source.addEventListener("append", (e) => {
      const more = data(e) as string;
      const at = new Date();
      setLog((l) => append(l, more, at));
    });
    source.addEventListener("state", (e) => {
      setState(data(e) as JobState);
      setStatus("following");
    });
    source.addEventListener("end", () => {
      source.close();
      setStatus("finished");
    });
    // The browser reconnects by itself (and the server then resends the tail),
    // unless the request was refused outright
    source.onerror = () =>
      setStatus(source.readyState === EventSource.CLOSED ? "finished" : "reconnecting");
    return () => source.close();
  }, [jobId]);
  return { log, state, status };
}

function JobTime({ value }: { value: number | null }) {
  if (value == null) return <Muted>—</Muted>;
  const date = new Date(value * 1000);
  return (
    <time dateTime={date.toISOString()} title={date.toLocaleString()}>
      {fmtTime(value)}
    </time>
  );
}

function fmtDuration(value: number | null | undefined): string | null {
  if (value == null) return null;
  const seconds = Math.round(value);
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  return [hours && `${hours}h`, minutes && `${minutes}m`, `${seconds % 60}s`]
    .filter(Boolean)
    .join(" ");
}

function fmtMemory(mib: number | null | undefined): string | null {
  if (mib == null) return null;
  const format = { maximumFractionDigits: 1 };
  return mib >= 1024
    ? `${(mib / 1024).toLocaleString(undefined, format)} GiB`
    : `${mib.toLocaleString(undefined, format)} MiB`;
}

function jobIds(value: unknown): number[] {
  if (typeof value === "number") return [value];
  return Array.isArray(value) ? value.filter((id): id is number => typeof id === "number") : [];
}

function UpstreamJobs({ stage, ids }: { stage: string; ids: number[] }) {
  if (!ids.length) return null;
  if (ids.length === 1)
    return (
      <Box>
        <Muted>{stage} job </Muted>
        <JobIdLink jobId={ids[0]} />
      </Box>
    );
  return (
    <Box component="details">
      <Box component="summary" sx={{ cursor: "pointer", width: "fit-content" }}>
        {stage} jobs ({ids.length})
      </Box>
      <Box sx={{ display: "flex", flexWrap: "wrap", gap: 1.25, mt: 0.5 }}>
        {ids.map((id) => (
          <span key={id}>
            Job <JobIdLink jobId={id} />
          </span>
        ))}
      </Box>
    </Box>
  );
}

const JobDetails = memo(function JobDetails({
  job,
  exitCode,
}: {
  job: Job;
  exitCode: number | null;
}) {
  const { context } = job.inputs;
  const members =
    typeof context === "object" && context && "members" in context ? jobIds(context.members) : [];
  const usage = job.condor_usage;
  const startedAt = job.started_at ?? usage?.started_at ?? null;
  const finishedAt = usage?.finished_at ?? job.finished_at;
  const elapsed =
    startedAt != null && finishedAt != null && finishedAt >= startedAt
      ? finishedAt - startedAt
      : null;
  const runtime = fmtDuration(elapsed);
  const condorWallTime = fmtDuration(usage?.wall_seconds);
  const userCpu = usage?.user_cpu_seconds;
  const systemCpu = usage?.system_cpu_seconds;
  const fields = [
    ["Created", <JobTime value={job.created_at} />],
    ["Submitted", <JobTime value={job.submitted_at} />],
    ["Started", <JobTime value={startedAt} />],
    ["Finished", <JobTime value={finishedAt} />],
    ["Runtime", runtime],
    ["Backend", [job.backend, job.backend_id].filter(Boolean).join(" · ")],
    ["Exit code", exitCode],
    ["Requested by", job.requested_by],
    ["Last output", job.last_output == null ? null : <JobTime value={job.last_output} />],
    ["Peak memory", fmtMemory(usage?.peak_memory_mib)],
    ["Requested memory", fmtMemory(usage?.requested_memory_mib)],
    ["CPU time", userCpu == null || systemCpu == null ? null : fmtDuration(userCpu + systemCpu)],
    ["User CPU time", systemCpu == null ? fmtDuration(userCpu) : null],
    ["System CPU time", userCpu == null ? fmtDuration(systemCpu) : null],
    ["CPUs allocated", usage?.allocated_cpus],
    [
      "CPUs requested",
      usage?.requested_cpus === usage?.allocated_cpus ? null : usage?.requested_cpus,
    ],
    ["Condor wall time", condorWallTime === runtime ? null : condorWallTime],
    ["Condor disk usage", usage?.disk_usage_kib == null ? null : `${usage.disk_usage_kib} KiB`],
    ["Last worker", usage?.last_host],
    ["Starts", usage?.starts],
    ["Exit signal", usage?.exit_signal],
  ] as const;
  return (
    <Paper
      variant="outlined"
      aria-label="Job details"
      component="section"
      sx={{ p: 1.5, mb: 1.5, fontSize: "0.875rem", overflowWrap: "anywhere" }}
    >
      <Box component="dl" sx={{ display: "flex", flexWrap: "wrap", gap: "0.5rem 2rem", m: 0 }}>
        {fields.map(
          ([label, value]) =>
            value != null &&
            value !== "" && (
              <Box key={label}>
                <Box component="dt" sx={{ color: "text.secondary" }}>
                  {label}
                </Box>
                <Box component="dd" sx={{ m: 0, fontVariantNumeric: "tabular-nums" }}>
                  {value}
                </Box>
              </Box>
            ),
        )}
      </Box>
      {job.message && (
        <Box sx={{ mt: 0.75 }}>
          <JobText text={job.message} />
        </Box>
      )}
      <Box sx={{ mt: 0.75, display: "grid", gap: 0.5 }}>
        {job.target.startsWith("run:") && job.demanded_by.length > 0 && (
          <Box>
            <Muted>Wanted by </Muted>
            <DatasetLinks names={job.demanded_by} />
          </Box>
        )}
        {members.length > 0 && (
          <Box>
            <Muted>{plural(members.length, "run")} </Muted>
            {compressRuns(members)}
            {typeof job.inputs.partial_of === "number" && ` (of ${job.inputs.partial_of})`}
          </Box>
        )}
        <UpstreamJobs stage="Reduce" ids={jobIds(job.inputs.reduce_job)} />
        <UpstreamJobs stage="Integration" ids={jobIds(job.inputs.integrate_jobs)} />
        <UpstreamJobs stage="XES" ids={jobIds(job.inputs.xes_jobs)} />
        <Box component="details">
          <Box component="summary" sx={{ cursor: "pointer", width: "fit-content" }}>
            Recorded inputs and metadata
          </Box>
          <Box
            component="pre"
            sx={{ m: 0, mt: 0.5, p: 1, bgcolor: "action.hover", maxHeight: 320, overflow: "auto" }}
          >
            {JSON.stringify(
              {
                fingerprint: job.fingerprint,
                input_hash: job.input_hash,
                cleared_at:
                  job.cleared_at == null ? null : new Date(job.cleared_at * 1000).toISOString(),
                cleared_by: job.cleared_by,
                inputs: job.inputs,
                stats: job.stats,
                condor_usage: usage,
              },
              null,
              2,
            )}
          </Box>
        </Box>
      </Box>
    </Paper>
  );
});

export default function JobLog() {
  const jobId = Number(useParams().id);
  return <JobLogPage key={jobId} jobId={jobId} />;
}

function JobLogPage({ jobId }: { jobId: number }) {
  const job = useQuery({
    queryKey: ["job", jobId],
    queryFn: () => call(client.GET("/api/jobs/{job_id}", { params: { path: { job_id: jobId } } })),
  });
  const { log, state, status } = useLogStream(jobId);
  const queryClient = useQueryClient();
  const cancel = useMutation({
    mutationFn: () =>
      call(client.POST("/api/jobs/{job_id}/cancel", { params: { path: { job_id: jobId } } })),
    // The log stream reports the new state
    onSuccess: () => queryClient.invalidateQueries(),
  });
  const { before, chunks } = log;
  const rows = useMemo(() => toRows(chunks), [chunks]);
  // Colours and bold from ANSI codes, each row carrying on the last's style
  const styled = useMemo(() => parseAnsiTexts(rows.map((r) => r.text)), [rows]);
  const pre = useRef<HTMLPreElement>(null);
  const [follow, setFollow] = useState(true);

  // Stay at the bottom as output arrives, unless scrolled up to read
  useLayoutEffect(() => {
    if (follow && pre.current) pre.current.scrollTop = pre.current.scrollHeight;
  }, [chunks, follow]);

  const j = job.data;
  const shown = state?.state ?? j?.state;
  const exitCode = state?.exit_code ?? j?.exit_code ?? null;
  const dataset = j && !j.target.startsWith("run:") ? j.demanded_by[0] : undefined;
  return (
    <>
      <Box sx={{ display: "flex", alignItems: "flex-start", gap: 2 }}>
        <Box sx={{ flexGrow: 1, minWidth: 0 }}>
          <PageTitle
            wide
            sub={
              j && (
                <>
                  {j.stage}{" "}
                  {dataset ? (
                    <Link to={`/datasets/${encodeURIComponent(dataset)}`}>{j.target}</Link>
                  ) : (
                    <TargetLink target={j.target} />
                  )}{" "}
                  · {j.approach} · <Muted>{j.workdir}</Muted>
                </>
              )
            }
          >
            Job {jobId} log
          </PageTitle>
        </Box>
        {shown && ACTIVE_JOB_STATES.includes(shown) && (
          <Button
            color="warning"
            variant="outlined"
            disabled={cancel.isPending}
            onClick={() => cancel.mutate()}
            sx={{ flexShrink: 0 }}
          >
            Cancel job
          </Button>
        )}
      </Box>
      <ErrorAlert error={job.error ?? cancel.error} />
      {j && <JobDetails job={j} exitCode={exitCode} />}
      <Box sx={{ display: "flex", gap: 1.5, alignItems: "center", mb: 1, flexWrap: "wrap" }}>
        {j?.suspect && shown === j.state ? (
          <JobStateChip job={j} />
        ) : (
          shown && (
            <StateChip
              state={shown}
              label={exitCode != null && shown !== "done" ? `${shown} (exit ${exitCode})` : shown}
            />
          )
        )}
        <Muted>
          {status === "following" && "following the log as it is written"}
          {status === "connecting" && "connecting…"}
          {status === "reconnecting" && "connection lost, reconnecting…"}
          {status === "finished" && "job finished: complete log shown"}
        </Muted>
        <Box sx={{ flexGrow: 1 }} />
        {!follow && (
          <Button size="small" onClick={() => setFollow(true)}>
            Jump to the end
          </Button>
        )}
        <MuiLink href={logUrl(jobId)} target="_blank" rel="noreferrer">
          plain text (whole log)
        </MuiLink>
      </Box>
      {j?.stage === "integrate" && shown && !ACTIVE_JOB_STATES.includes(shown) && (
        <RefinedGeometry jobId={jobId} />
      )}
      {j && (j.stage === "xes" || j.stage === "xes_reduce") && shown === "done" && (
        <Box component="details" open sx={{ mb: 1.5 }}>
          <Box component="summary" sx={{ cursor: "pointer", mb: 1 }}>
            Spectra
          </Box>
          <XesSpectra jobId={jobId} />
        </Box>
      )}
      <Box
        component="pre"
        ref={pre}
        onScroll={(e) => {
          const el = e.currentTarget;
          setFollow(el.scrollHeight - el.scrollTop - el.clientHeight < BOTTOM_SLACK);
        }}
        sx={{
          fontFamily: "monospace",
          fontSize: 12,
          bgcolor: "action.hover",
          p: 1.25,
          m: 0,
          borderRadius: 1,
          overflow: "auto",
          whiteSpace: "pre-wrap",
          overflowWrap: "anywhere",
          height: "calc(100vh - 230px)",
          minHeight: 240,
        }}
      >
        {before.bytes > 0 && (
          <Box sx={{ color: "text.secondary", fontStyle: "italic", mb: 0.5 }}>
            {beforeText(before)}
          </Box>
        )}
        {rows.some((r) => r.text)
          ? rows.map((r, i) => (
              <Box key={i} sx={{ display: "flex" }}>
                <Box
                  component="span"
                  title={r.title}
                  sx={{
                    flex: "0 0 9ch",
                    color: "text.disabled",
                    userSelect: "none",
                  }}
                >
                  {r.time}
                </Box>
                <Box component="span" sx={{ flex: 1, minWidth: 0 }}>
                  <AnsiSpans spans={styled[i]} />
                </Box>
              </Box>
            ))
          : status === "connecting"
            ? ""
            : "(no log yet)"}
      </Box>
    </>
  );
}
