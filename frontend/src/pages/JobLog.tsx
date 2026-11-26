import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import MuiLink from "@mui/material/Link";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useParams } from "react-router";
import { call, client, logStreamUrl, logUrl } from "../api/client";
import { ErrorAlert, Muted, PageTitle, StateChip, TargetLink } from "../components/common";

// Keep the page responsive on a huge log: only the end is kept
const MAX_CHARS = 2_000_000;
// Within this many pixels of the bottom counts as "at the bottom"
const BOTTOM_SLACK = 40;

type Status = "connecting" | "following" | "reconnecting" | "finished";
type JobState = { state: string; exit_code: number | null };

// A piece of the log and when it arrived (null: already there when the page
// connected). Each piece starts at the beginning of a line.
type Chunk = { at: Date | null; text: string };

function trim(chunks: Chunk[]): Chunk[] {
  let total = 0;
  for (const c of chunks) total += c.text.length;
  if (total <= MAX_CHARS) return chunks;
  const out = [...chunks];
  while (out.length > 1 && total - out[0].text.length > MAX_CHARS) {
    total -= out.shift()!.text.length;
  }
  const first = out[0];
  if (total > MAX_CHARS) {
    const cut = first.text.indexOf("\n", total - MAX_CHARS);
    out[0] = { ...first, text: cut < 0 ? "" : first.text.slice(cut + 1) };
  }
  out.unshift({ at: null, text: "[... earlier output not shown ...]\n" });
  return out;
}

/** Add new output, continuing an unfinished last line in its own chunk. */
function append(chunks: Chunk[], more: string, at: Date): Chunk[] {
  const out = [...chunks];
  const last = out[out.length - 1];
  if (last && last.text && !last.text.endsWith("\n")) {
    const nl = more.indexOf("\n");
    const head = nl < 0 ? more : more.slice(0, nl + 1);
    out[out.length - 1] = { ...last, text: last.text + head };
    more = more.slice(head.length);
  }
  if (more) out.push({ at, text: more });
  return trim(out);
}

const timeFormat = new Intl.DateTimeFormat(undefined, {
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});

/** Follow a job's log over server-sent events. */
function useLogStream(jobId: number) {
  const [chunks, setChunks] = useState<Chunk[]>([]);
  const [state, setState] = useState<JobState | null>(null);
  const [status, setStatus] = useState<Status>("connecting");
  useEffect(() => {
    const source = new EventSource(logStreamUrl(jobId));
    const data = (e: Event) => JSON.parse((e as MessageEvent<string>).data) as unknown;
    source.addEventListener("reset", (e) => {
      setChunks(trim([{ at: null, text: data(e) as string }]));
      setStatus("following");
    });
    source.addEventListener("append", (e) => {
      const more = data(e) as string;
      const at = new Date();
      setChunks((c) => append(c, more, at));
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
  return { chunks, state, status };
}

export default function JobLog() {
  const jobId = Number(useParams().id);
  const job = useQuery({
    queryKey: ["job", jobId],
    queryFn: () => call(client.GET("/api/jobs/{job_id}", { params: { path: { job_id: jobId } } })),
  });
  const { chunks, state, status } = useLogStream(jobId);
  const pre = useRef<HTMLPreElement>(null);
  const [follow, setFollow] = useState(true);

  // Stay at the bottom as output arrives, unless scrolled up to read
  useLayoutEffect(() => {
    if (follow && pre.current) pre.current.scrollTop = pre.current.scrollHeight;
  }, [chunks, follow]);

  const j = job.data;
  const shown = state?.state ?? j?.state;
  return (
    <>
      <PageTitle
        sub={
          j && (
            <>
              {j.stage} <TargetLink target={j.target} /> · {j.approach} · <Muted>{j.workdir}</Muted>
            </>
          )
        }
      >
        Job {jobId} log
      </PageTitle>
      <ErrorAlert error={job.error} />
      <Box sx={{ display: "flex", gap: 1.5, alignItems: "center", mb: 1, flexWrap: "wrap" }}>
        {shown && (
          <StateChip
            state={shown}
            label={
              state?.exit_code != null && shown !== "done"
                ? `${shown} (exit ${state.exit_code})`
                : shown
            }
          />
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
          plain text
        </MuiLink>
      </Box>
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
        {chunks.some((c) => c.text)
          ? chunks.map((c, i) => (
              <Box key={i} sx={{ display: "flex" }}>
                <Box
                  component="span"
                  title={c.at ? `arrived ${c.at.toLocaleString()}` : undefined}
                  sx={{
                    flex: "0 0 9ch",
                    color: "text.disabled",
                    userSelect: "none",
                  }}
                >
                  {c.at && timeFormat.format(c.at)}
                </Box>
                <Box component="span" sx={{ flex: 1, minWidth: 0 }}>
                  {c.text}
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
