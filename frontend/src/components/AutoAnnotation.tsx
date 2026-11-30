import Alert from "@mui/material/Alert";
import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import TextField from "@mui/material/TextField";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { call, client, type Schemas } from "../api/client";
import { useSampleDisplays } from "../api/samples";
import { compressRuns, fmtTime } from "../format";
import { useWho } from "../who";
import { ErrorAlert } from "./common";

type Rule = Schemas["AutoAnnotationOut"];

function minutes(seconds: number | null | undefined): string {
  if (seconds == null) return "?";
  return seconds < 90 ? `${Math.round(seconds)} s` : `${Math.round(seconds / 60)} min`;
}

/** What a rule does to each run, e.g. "sample cld · chip A3 · tags +x −y". */
function describeRule(rule: Rule, sampleName: string): string {
  const parts = [];
  if (rule.sample) parts.push(`sample ${sampleName}`);
  if (rule.chip) parts.push(`chip ${rule.chip}`);
  const tags = [...rule.add_tags.map((t) => `+${t}`), ...rule.remove_tags.map((t) => `−${t}`)];
  if (tags.length) parts.push(`tags ${tags.join(" ")}`);
  if (rule.notes) parts.push(`notes “${rule.notes}”`);
  if (rule.clear.length) parts.push(`clears ${rule.clear.join(", ")}`);
  return parts.join(" · ");
}

/** The annotations being applied to new runs, if any, with a Stop button. */
export function AutoAnnotationBanner() {
  const { sampleLabel } = useSampleDisplays();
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
  const [stopAt, setStopAt] = useState("");
  const stopAtMutation = useMutation({
    mutationFn: (at: number) =>
      call(client.POST("/api/auto-annotation/stop-at", { body: { who, at } })),
    onSuccess: () => {
      setStopAt("");
      queryClient.invalidateQueries();
    },
  });
  const rule = status.data?.active;
  const expiry = status.data?.expiry;
  const at = Number(stopAt);
  if (!rule || !expiry) return null;
  return (
    <>
      <ErrorAlert error={stop.error ?? stopAtMutation.error} />
      <Alert
        severity="info"
        sx={{ mb: 2 }}
        action={
          <Box sx={{ display: "flex", gap: 1, alignItems: "center" }}>
            <Button color="inherit" disabled={stop.isPending} onClick={() => stop.mutate()}>
              Stop
            </Button>
            <TextField
              label="Stop at"
              type="number"
              size="small"
              value={stopAt}
              onChange={(e) => setStopAt(e.target.value)}
              slotProps={{ htmlInput: { min: rule.from_run, "aria-label": "Stop at run" } }}
              sx={{ width: 90 }}
            />
            <Button
              color="inherit"
              disabled={stopAtMutation.isPending || !stopAt || at < rule.from_run}
              onClick={() => stopAtMutation.mutate(at)}
            >
              Stop at
            </Button>
          </Box>
        }
      >
        <b>New runs from {rule.from_run} get: </b>
        {describeRule(rule, sampleLabel(rule.sample))}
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
