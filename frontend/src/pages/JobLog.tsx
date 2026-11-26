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

function trim(text: string): string {
  if (text.length <= MAX_CHARS) return text;
  const cut = text.indexOf("\n", text.length - MAX_CHARS);
  return "[... earlier output not shown ...]\n" + text.slice(cut + 1);
}

/** Follow a job's log over server-sent events. */
function useLogStream(jobId: number) {
  const [text, setText] = useState("");
  const [state, setState] = useState<JobState | null>(null);
  const [status, setStatus] = useState<Status>("connecting");
  useEffect(() => {
    const source = new EventSource(logStreamUrl(jobId));
    const data = (e: Event) => JSON.parse((e as MessageEvent<string>).data) as unknown;
    source.addEventListener("reset", (e) => {
      setText(trim(data(e) as string));
      setStatus("following");
    });
    source.addEventListener("append", (e) => {
      const more = data(e) as string;
      setText((t) => trim(t + more));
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
  return { text, state, status };
}

export default function JobLog() {
  const jobId = Number(useParams().id);
  const job = useQuery({
    queryKey: ["job", jobId],
    queryFn: () => call(client.GET("/api/jobs/{job_id}", { params: { path: { job_id: jobId } } })),
  });
  const { text, state, status } = useLogStream(jobId);
  const pre = useRef<HTMLPreElement>(null);
  const [follow, setFollow] = useState(true);

  // Stay at the bottom as output arrives, unless scrolled up to read
  useLayoutEffect(() => {
    if (follow && pre.current) pre.current.scrollTop = pre.current.scrollHeight;
  }, [text, follow]);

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
        {text || (status === "connecting" ? "" : "(no log yet)")}
      </Box>
    </>
  );
}
