import Alert from "@mui/material/Alert";
import Button from "@mui/material/Button";
import Checkbox from "@mui/material/Checkbox";
import Dialog from "@mui/material/Dialog";
import DialogActions from "@mui/material/DialogActions";
import DialogContent from "@mui/material/DialogContent";
import DialogTitle from "@mui/material/DialogTitle";
import FormControlLabel from "@mui/material/FormControlLabel";
import TextField from "@mui/material/TextField";
import Typography from "@mui/material/Typography";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useNavigate } from "react-router";
import { call, client } from "../api/client";
import { useWho } from "../who";
import { ErrorAlert, JobIdLink, JobText, Link } from "./common";
import { launchToast } from "./jobLaunch";
import { useNotify } from "./notify";

/** Whether a run's tags mark it as a reference foil for XES calibration. */
// eslint-disable-next-line react-refresh/only-export-components
export const isFoil = (tags: string[]) => tags.some((t) => t.toLowerCase() === "foil");

/** The outcome of one run's calibration request. */
type Outcome = { run: number; job_id: number | null; outcome: string };

/**
 * "Generate XES calibration": asks for the options, queues an xes_calibrate
 * job and opens it on the XES calibration page. Without `run`, the dialog asks
 * for one too. `runs` instead calibrates several foil runs at once, the same
 * options on each; `initial` prefills the options from an earlier
 * calibration's (its find_rois/element).
 */
export function CalibrateButton({
  run,
  runs = [],
  initial,
  variant = "contained",
  label = "Generate XES calibration",
  size,
}: {
  run?: number;
  /** Several foil runs at once (instead of `run`): the options go on each */
  runs?: number[];
  /** Prefill the options from an earlier calibration's (its find_rois/element) */
  initial?: { find_rois?: boolean; element?: string };
  variant?: "contained" | "outlined";
  label?: string;
  size?: "small" | "medium";
}) {
  const [open, setOpen] = useState(false);
  const [runText, setRunText] = useState(run != null ? String(run) : "");
  const [element, setElement] = useState(initial?.element ?? "Fe");
  // Find afresh is the default: a new calibration needs it, and it is the
  // safe choice when a run's last options are unknown
  const [findRois, setFindRois] = useState(initial?.find_rois ?? true);
  const { who } = useWho();
  const notify = useNotify();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const effectiveRun = run ?? (runs.length === 1 ? runs[0] : undefined);
  const multi = runs.length > 1;
  const start = useMutation({
    mutationFn: async (force: boolean) => {
      const targets = effectiveRun != null ? [effectiveRun] : multi ? runs : [Number(runText)];
      const out: Outcome[] = [];
      for (const r of targets) {
        const res = await call(
          client.POST("/api/xes/calibrate", {
            body: { run: r, element, find_rois: findRois, who, force },
          }),
        );
        out.push({ run: r, job_id: res.job_id, outcome: res.outcome });
      }
      return out;
    },
    onSuccess: (results) => {
      queryClient.invalidateQueries();
      const single = multi ? null : results[0];
      // Made already with these options: ask whether to make it again
      if (single?.outcome.startsWith("already done")) return;
      const queued = results.filter((r) => r.outcome.startsWith("queued"));
      const toast = launchToast(queued.map((r) => [`run:${r.run}`, r.outcome]));
      if (toast) notify(toast.message);
      else if (single) notify(<JobText text={single.outcome} />);
      if (single) {
        if (single.job_id != null) {
          setOpen(false);
          navigate(`/xes?job=${single.job_id}`);
        }
      } else if (queued.length === results.length) {
        setOpen(false);
      }
    },
  });
  const data = start.data;
  const single = data && !multi ? data[0] : null;
  const notQueued = single && single.job_id == null ? single.outcome : null;
  const doneAlready =
    single != null && single.job_id != null && single.outcome.startsWith("already done")
      ? single.job_id
      : null;
  const alreadyDone = (data ?? []).filter(
    (r) => r.job_id != null && r.outcome.startsWith("already done"),
  );
  const notStarted = (data ?? []).filter((r) => r.job_id == null);
  const started = (data ?? []).filter(
    (r) => r.job_id != null && !r.outcome.startsWith("already done"),
  );
  const runAgain = doneAlready != null || (multi && data != null && alreadyDone.length > 0);
  return (
    <>
      <Button variant={variant} size={size} onClick={() => setOpen(true)}>
        {label}
      </Button>
      <Dialog open={open} onClose={() => setOpen(false)} maxWidth="sm" fullWidth>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            e.stopPropagation();
            start.mutate(false);
          }}
        >
          <DialogTitle>
            Generate an XES calibration
            {effectiveRun != null ? ` from run ${effectiveRun}` : ""}
          </DialogTitle>
          <DialogContent dividers>
            <ErrorAlert error={start.error} title="Not started." />
            {notQueued && <ErrorAlert error={new Error(notQueued)} title="Not started." />}
            {doneAlready != null && (
              <Alert
                severity="info"
                sx={{ mb: 2 }}
                action={
                  <Button
                    color="inherit"
                    onClick={() => {
                      setOpen(false);
                      navigate(`/xes?job=${doneAlready}`);
                    }}
                  >
                    Open it
                  </Button>
                }
              >
                Job {doneAlready} already made this calibration, with the same xes and options. Run
                again anyway to make another.
              </Alert>
            )}
            {multi && notStarted.length > 0 && (
              <Alert severity="error" sx={{ mb: 2 }}>
                <b>Not started.</b>
                {notStarted.map((r) => (
                  <Typography key={r.run} component="div">
                    Run {r.run}: <JobText text={r.outcome} />
                  </Typography>
                ))}
              </Alert>
            )}
            {multi && alreadyDone.length > 0 && (
              <Alert severity="info" sx={{ mb: 2 }}>
                {alreadyDone.map((r) => (
                  <Typography key={r.run} component="div">
                    Run {r.run} already has this calibration, with the same xes and options (job{" "}
                    <JobIdLink jobId={r.job_id!} />
                    ).
                  </Typography>
                ))}
              </Alert>
            )}
            {multi && started.length > 0 && (
              <Alert severity="success" sx={{ mb: 2 }}>
                {started.map((r) => (
                  <Typography key={r.run} component="div">
                    Run {r.run}: <JobText text={r.outcome} />
                  </Typography>
                ))}
              </Alert>
            )}
            <Typography sx={{ mb: 2 }}>
              {multi ? (
                <>
                  Fits each analyser crystal's reference lines in these runs' Jungfrau data (
                  <code>xes calibrate</code>), with the same options. You can look at each result
                  before using it for any runs.
                </>
              ) : (
                <>
                  Fits each analyser crystal's reference lines in this run's Jungfrau data (
                  <code>xes calibrate</code>). You can look at the result before using it for any
                  runs.
                </>
              )}
            </Typography>
            {multi && (
              <Typography sx={{ mb: 2 }}>
                Foil runs:{" "}
                {runs.map((r, i) => (
                  <span key={r}>
                    {i > 0 && ", "}
                    <Link to={`/runs/${r}`}>{r}</Link>
                  </span>
                ))}
              </Typography>
            )}
            {effectiveRun == null && !multi && (
              <TextField
                label="Foil run"
                required
                autoFocus
                value={runText}
                onChange={(e) => {
                  setRunText(e.target.value);
                  start.reset();
                }}
                slotProps={{ htmlInput: { inputMode: "numeric", pattern: "[0-9]+" } }}
                sx={{ mb: 2, width: 160, display: "block" }}
              />
            )}
            <FormControlLabel
              control={
                <Checkbox
                  checked={findRois}
                  onChange={(e) => {
                    setFindRois(e.target.checked);
                    start.reset();
                  }}
                />
              }
              label="Find the crystals again (xes find-rois)"
            />
            <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
              {multi
                ? "Otherwise the previous calibration's crystals are refitted as they are. Either way they are drawn on each run, so you can see whether they have drifted."
                : "Otherwise the previous calibration's crystals are refitted as they are. Either way they are drawn on this run, so you can see whether they have drifted."}
            </Typography>
            <TextField
              label="Element"
              required
              disabled={!findRois}
              value={element}
              onChange={(e) => {
                setElement(e.target.value);
                start.reset();
              }}
              helperText="The foil's, for finding the crystals"
              sx={{ width: 160 }}
            />
          </DialogContent>
          <DialogActions>
            <Button onClick={() => setOpen(false)}>Cancel</Button>
            {runAgain ? (
              <Button
                variant="contained"
                disabled={start.isPending}
                onClick={() => start.mutate(true)}
              >
                Run again anyway
              </Button>
            ) : multi && data != null ? (
              <Button variant="contained" onClick={() => setOpen(false)}>
                Done
              </Button>
            ) : (
              <Button
                type="submit"
                variant="contained"
                disabled={start.isPending || (effectiveRun == null && !multi && !runText)}
              >
                Start
              </Button>
            )}
          </DialogActions>
        </form>
      </Dialog>
    </>
  );
}
