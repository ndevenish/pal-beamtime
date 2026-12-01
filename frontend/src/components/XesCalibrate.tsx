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
import { ErrorAlert, JobText } from "./common";
import { launchToast } from "./jobLaunch";
import { useNotify } from "./notify";

/** Whether a run's tags mark it as a reference foil for XES calibration. */
// eslint-disable-next-line react-refresh/only-export-components
export const isFoil = (tags: string[]) => tags.some((t) => t.toLowerCase() === "foil");

/**
 * "Generate XES calibration": asks for the options, queues an xes_calibrate
 * job and opens it on the XES calibration page. Without `run`, the dialog asks
 * for one too.
 */
export function CalibrateButton({
  run,
  variant = "contained",
  label = "Generate XES calibration",
  size,
}: {
  run?: number;
  variant?: "contained" | "outlined";
  label?: string;
  size?: "small" | "medium";
}) {
  const [open, setOpen] = useState(false);
  const [runText, setRunText] = useState(run != null ? String(run) : "");
  const [element, setElement] = useState("Fe");
  const [findRois, setFindRois] = useState(false);
  const { who } = useWho();
  const notify = useNotify();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const start = useMutation({
    mutationFn: (force: boolean) =>
      call(
        client.POST("/api/xes/calibrate", {
          body: { run: Number(runText), element, find_rois: findRois, who, force },
        }),
      ),
    onSuccess: (r) => {
      queryClient.invalidateQueries();
      // Made already with these options: ask whether to make it again
      if (r.outcome.startsWith("already done")) return;
      notify(launchToast([[`run:${runText}`, r.outcome]])?.message ?? <JobText text={r.outcome} />);
      if (r.job_id != null) {
        setOpen(false);
        navigate(`/xes?job=${r.job_id}`);
      }
    },
  });
  const notQueued = start.data && start.data.job_id == null ? start.data.outcome : null;
  const doneAlready =
    start.data?.outcome.startsWith("already done") && start.data.job_id != null
      ? start.data.job_id
      : null;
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
            Generate an XES calibration{run != null ? ` from run ${run}` : ""}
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
            <Typography sx={{ mb: 2 }}>
              Fits each analyser crystal's reference lines in this run's Jungfrau data (
              <code>xes calibrate</code>). You can look at the result before using it for any runs.
            </Typography>
            {run == null && (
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
              Otherwise the previous calibration's crystals are refitted as they are. Either way
              they are drawn on this run, so you can see whether they have drifted.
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
            {doneAlready != null ? (
              <Button
                variant="contained"
                disabled={start.isPending}
                onClick={() => start.mutate(true)}
              >
                Run again anyway
              </Button>
            ) : (
              <Button type="submit" variant="contained" disabled={start.isPending || !runText}>
                Start
              </Button>
            )}
          </DialogActions>
        </form>
      </Dialog>
    </>
  );
}
