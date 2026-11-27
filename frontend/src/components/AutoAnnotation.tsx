import Alert from "@mui/material/Alert";
import Button from "@mui/material/Button";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { call, client, type Schemas } from "../api/client";
import { compressRuns, fmtTime } from "../format";
import { useWho } from "../who";
import { ErrorAlert } from "./common";

type Rule = Schemas["AutoAnnotationOut"];

function minutes(seconds: number | null | undefined): string {
  if (seconds == null) return "?";
  return seconds < 90 ? `${Math.round(seconds)} s` : `${Math.round(seconds / 60)} min`;
}

/** What a rule does to each run, e.g. "sample cld · chip A3 · tags +x −y". */
function describeRule(rule: Rule): string {
  const parts = [];
  if (rule.sample) parts.push(`sample ${rule.sample}`);
  if (rule.chip) parts.push(`chip ${rule.chip}`);
  const tags = [...rule.add_tags.map((t) => `+${t}`), ...rule.remove_tags.map((t) => `−${t}`)];
  if (tags.length) parts.push(`tags ${tags.join(" ")}`);
  if (rule.notes) parts.push(`notes “${rule.notes}”`);
  if (rule.clear.length) parts.push(`clears ${rule.clear.join(", ")}`);
  return parts.join(" · ");
}

/** The annotations being applied to new runs, if any, with a Stop button. */
export function AutoAnnotationBanner() {
  const { who } = useWho();
  const queryClient = useQueryClient();
  const status = useQuery({
    queryKey: ["auto-annotation"],
    queryFn: () => call(client.GET("/api/auto-annotation")),
  });
  const stop = useMutation({
    mutationFn: () => call(client.POST("/api/auto-annotation/stop", { body: { who } })),
    onSuccess: () => queryClient.invalidateQueries(),
  });
  const rule = status.data?.active;
  const expiry = status.data?.expiry;
  if (!rule || !expiry) return null;
  return (
    <>
      <ErrorAlert error={stop.error} />
      <Alert
        severity="info"
        sx={{ mb: 2 }}
        action={
          <Button color="inherit" disabled={stop.isPending} onClick={() => stop.mutate()}>
            Stop
          </Button>
        }
      >
        <b>New runs from {rule.from_run} get: </b>
        {describeRule(rule)}
        {" — "}set by {rule.created_by ?? "?"} at {fmtTime(rule.created_at)}
        {rule.runs.length > 0 ? `; applied to ${compressRuns(rule.runs)}` : "; no new runs yet"}.
        <br />
        Stops at {fmtTime(expiry.deadline)} unless more runs arrive
        {expiry.latest_gap != null
          ? ` (${minutes(expiry.period)} after the latest: its gap of ${minutes(expiry.latest_gap)} + the median ${minutes(expiry.median_gap)})`
          : ` (${minutes(expiry.period)}: too few arrivals yet to measure the gap)`}
        .
      </Alert>
    </>
  );
}
