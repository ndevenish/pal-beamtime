import Alert from "@mui/material/Alert";
import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import Checkbox from "@mui/material/Checkbox";
import FormControlLabel from "@mui/material/FormControlLabel";
import CircularProgress from "@mui/material/CircularProgress";
import Dialog from "@mui/material/Dialog";
import DialogActions from "@mui/material/DialogActions";
import DialogContent from "@mui/material/DialogContent";
import DialogTitle from "@mui/material/DialogTitle";
import TextField from "@mui/material/TextField";
import Typography from "@mui/material/Typography";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, type ReactNode } from "react";
import { call, client, type Preview, type Schemas } from "../api/client";
import { useCanEdit } from "../api/queries";
import { useWho } from "../who";
import { ErrorAlert, JobText, Muted } from "./common";
import { useNotify } from "./notify";

const STAGES = ["integrate", "reduce", "downstream", "xes", "xes_reduce"];
const truncate = (text: string, n = 300) => (text.length > n ? `${text.slice(0, n)}…` : text);

/** A unified diff, coloured. Skips the ---/+++ header lines. */
export function Diff({ lines }: { lines: string[] }) {
  return (
    <Box
      component="pre"
      sx={{
        fontFamily: "monospace",
        fontSize: 12,
        lineHeight: 1.4,
        bgcolor: "action.hover",
        p: 1.25,
        borderRadius: 1,
        overflowX: "auto",
        m: 0,
      }}
    >
      {lines.slice(2).map((line, i) => {
        const color = line.startsWith("@@")
          ? "text.secondary"
          : line.startsWith("+")
            ? "success.main"
            : line.startsWith("-")
              ? "error.main"
              : undefined;
        return (
          <Box key={i} component="span" sx={{ color, display: "block" }}>
            {line || " "}
          </Box>
        );
      })}
    </Box>
  );
}

function P({ children }: { children: ReactNode }) {
  return <Typography sx={{ mb: 1 }}>{children}</Typography>;
}

/** What a config change would do to existing results. */
export function ImpactView({
  impact,
  notes = [],
}: {
  impact: Schemas["ImpactOut"];
  /** What else saving does (a rename moving results), said first */
  notes?: string[];
}) {
  const runText = (runs: number[]) => runs.join(", ");
  return (
    <Box>
      {notes.map((n) => (
        <P key={n}>{n}</P>
      ))}
      {impact.empty && (
        <Muted>
          {notes.length
            ? "Nothing needs redoing, and no pending run or other dataset is affected."
            : "No existing result, pending run or dataset is affected."}
        </Muted>
      )}
      {impact.blocked.length > 0 && (
        <Alert severity="error" sx={{ mb: 1 }}>
          <b>{impact.blocked.length} confirmed runs could no longer be processed:</b>
          <Box component="ul" sx={{ m: 0, pl: 2 }}>
            {impact.blocked.slice(0, 20).map((c) => (
              <li key={c.target}>
                {c.target}: <JobText text={c.detail} />
              </li>
            ))}
            {impact.blocked.length > 20 && <li>… and {impact.blocked.length - 20} more</li>}
          </Box>
        </Alert>
      )}
      {impact.pending_blocked.length > 0 && (
        <Alert severity="error" sx={{ mb: 1 }}>
          <b>{impact.pending_blocked.length} pending runs could no longer be confirmed:</b>{" "}
          {runText(impact.pending_blocked)}
        </Alert>
      )}
      {STAGES.map((stage) => {
        const rerun = impact.rerun[stage] ?? [];
        const restored = impact.restored[stage] ?? [];
        const added = impact.added[stage] ?? [];
        const removed = impact.removed[stage] ?? [];
        const hours = impact.job_hours[stage];
        return (
          <Box key={stage}>
            {rerun.length > 0 && (
              <>
                <P>
                  <b>
                    {rerun.length} {stage} results would need redoing
                  </b>
                  {hours && (
                    <Muted> (about {hours.toFixed(1)} job-hours at the recent average)</Muted>
                  )}
                  .{" "}
                  <Muted>
                    {stage === "integrate" || stage === "xes"
                      ? "They go to the Stale page; nothing is resubmitted until someone asks."
                      : stage === "reduce"
                        ? "Datasets are reduced again once their runs are current."
                        : stage === "xes_reduce"
                          ? "Datasets are reduced again once their runs' XES is current."
                          : "Redone after their reduce results."}
                  </Muted>
                </P>
                <details style={{ marginBottom: 8 }}>
                  <summary>Show them</summary>
                  <Box component="ul" sx={{ m: 0 }}>
                    {rerun.slice(0, 200).map((c) => (
                      <li key={c.target}>
                        {c.target}: {c.after}
                        {c.detail && <JobText text={` (${c.detail})`} />}
                      </li>
                    ))}
                  </Box>
                </details>
              </>
            )}
            {restored.length > 0 && (
              <P>
                <b>
                  {restored.length} {stage} results become current again
                </b>{" "}
                <Muted>(an earlier result matches the new settings)</Muted>:{" "}
                {truncate(restored.map((c) => c.target).join(", "))}
              </P>
            )}
            {added.length > 0 && (
              <P>
                <b>New {stage} targets:</b> {truncate(added.join(", "))}
                {stage === "reduce" && <Muted> (reduced automatically once complete)</Muted>}
              </P>
            )}
            {removed.length > 0 && (
              <P>
                <b>No longer {stage} targets:</b> {truncate(removed.join(", "))}{" "}
                <Muted>(existing results stay on disk)</Muted>
              </P>
            )}
          </Box>
        );
      })}
      {impact.pending_unblocked.length > 0 && (
        <P>
          <b>{impact.pending_unblocked.length} pending runs could now be confirmed:</b>{" "}
          {runText(impact.pending_unblocked)}
        </P>
      )}
      {impact.warnings_added.length > 0 && (
        <Alert severity="warning" sx={{ mb: 1 }}>
          <b>New warnings:</b>
          <Box component="ul" sx={{ m: 0, pl: 2 }}>
            {impact.warnings_added.map((w) => (
              <li key={w}>{w}</li>
            ))}
          </Box>
        </Alert>
      )}
      {impact.warnings_removed.length > 0 && (
        <>
          <b>Fixed warnings:</b>
          <Box component="ul" sx={{ mt: 0 }}>
            {impact.warnings_removed.map((w) => (
              <li key={w}>{w}</li>
            ))}
          </Box>
        </>
      )}
    </Box>
  );
}

function PreviewDialog({
  preview,
  onClose,
  onSaved,
}: {
  preview: Preview;
  onClose: () => void;
  onSaved: () => void;
}) {
  const { who, setWho, fixed } = useWho();
  const [name, setName] = useState(who);
  const [message, setMessage] = useState(preview.message);
  const [deleteJobs, setDeleteJobs] = useState(false);
  const notify = useNotify();
  const queryClient = useQueryClient();
  const commit = useMutation({
    mutationFn: () =>
      call(
        client.POST("/api/config/commit", {
          body: {
            new_text: preview.new_text,
            base_hash: preview.base_hash,
            message,
            who: name,
            // A dataset rename moves its results along (rename.py)
            renames: preview.renames,
            ...(deleteJobs && preview.delete_approach
              ? { delete_approach: preview.delete_approach, delete_outputs: preview.delete_outputs }
              : {}),
          },
        }),
      ),
    onSuccess: () => {
      if (!fixed && name !== who) setWho(name);
      notify("Saved");
      queryClient.invalidateQueries();
      onSaved();
    },
  });
  return (
    <Dialog open onClose={onClose} maxWidth="lg" fullWidth>
      <DialogTitle>
        Check before saving: <JobText text={preview.message} />
      </DialogTitle>
      <DialogContent dividers>
        {preview.unchanged ? (
          <Typography>This makes no change to the file.</Typography>
        ) : (
          <>
            <Typography variant="h3" sx={{ mb: 1 }}>
              Effect on results
            </Typography>
            <ImpactView impact={preview.impact} notes={preview.notes} />
            {preview.delete_approach && (
              <FormControlLabel
                control={
                  <Checkbox
                    checked={deleteJobs}
                    onChange={(e) => setDeleteJobs(e.target.checked)}
                  />
                }
                label={`Also permanently delete ${preview.delete_approach.job_ids.length} jobs and their outputs`}
              />
            )}
            {deleteJobs && preview.delete_outputs.length > 0 && (
              <details>
                <summary>{preview.delete_outputs.length} output directories</summary>
                <ul>
                  {preview.delete_outputs.map((path) => (
                    <li key={path}>{path}</li>
                  ))}
                </ul>
              </details>
            )}
            <Typography variant="h3" sx={{ mt: 2, mb: 1 }}>
              Change to the config file
            </Typography>
            <Diff lines={preview.diff} />
          </>
        )}
      </DialogContent>
      {!preview.unchanged && (
        <Box sx={{ px: 3, pt: 2 }}>
          <ErrorAlert error={commit.error} title="Not saved." />
        </Box>
      )}
      <DialogActions sx={{ px: 3, pb: 2, gap: 1, flexWrap: "wrap" }}>
        {preview.unchanged ? (
          <Button onClick={onClose}>Back</Button>
        ) : (
          <Box
            component="form"
            sx={{ display: "flex", gap: 1, alignItems: "center", flexWrap: "wrap", width: "100%" }}
            onSubmit={(e) => {
              // React events bubble through portals: keep this out of any enclosing form
              e.preventDefault();
              e.stopPropagation();
              commit.mutate();
            }}
          >
            <TextField
              label="Who"
              required
              value={fixed ? who : name}
              disabled={fixed}
              onChange={(e) => setName(e.target.value)}
            />
            <TextField
              label="Description"
              value={message}
              onChange={(e) => setMessage(e.target.value)}
              sx={{ flexGrow: 1, minWidth: 300 }}
            />
            <Button onClick={onClose}>Cancel</Button>
            <Button type="submit" variant="contained" disabled={commit.isPending || !name.trim()}>
              Save
            </Button>
          </Box>
        )}
      </DialogActions>
    </Dialog>
  );
}

/**
 * One config edit: `check(request)` asks the server for a preview, which opens a
 * dialog showing its effect and diff with a Save button. Errors from the check
 * (bad input, file changed) are in `error`, for the form to show.
 */
// eslint-disable-next-line react-refresh/only-export-components
export function useConfigEdit(onSaved?: () => void) {
  const [preview, setPreview] = useState<Preview>();
  const mutation = useMutation({
    mutationFn: (request: () => Promise<Preview>) => request(),
    onSuccess: setPreview,
  });
  const checking = mutation.isPending;
  // A check can take a moment on a busy server: show that it is working
  useEffect(() => {
    if (!checking) return;
    document.body.classList.add("pal-busy");
    return () => document.body.classList.remove("pal-busy");
  }, [checking]);
  const dialog = preview && (
    <PreviewDialog
      key={preview.new_text + preview.base_hash}
      preview={preview}
      onClose={() => setPreview(undefined)}
      onSaved={() => {
        setPreview(undefined);
        mutation.reset();
        onSaved?.();
      }}
    />
  );
  return {
    check: mutation.mutate,
    checking,
    error: mutation.error,
    reset: mutation.reset,
    dialog,
  };
}

/** Submits the form; while `checking` it is disabled and shows a spinner. */
export function CheckButton({ checking, disabled }: { checking?: boolean; disabled?: boolean }) {
  const canEdit = useCanEdit();
  return (
    <Button
      type="submit"
      variant="contained"
      disabled={checking || disabled || !canEdit}
      title={canEdit ? undefined : "View only: you can't change this visit"}
      startIcon={checking ? <CircularProgress size={16} color="inherit" /> : undefined}
    >
      {checking ? "Checking…" : "Check"}
    </Button>
  );
}
