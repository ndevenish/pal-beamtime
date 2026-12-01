import Alert from "@mui/material/Alert";
import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import Checkbox from "@mui/material/Checkbox";
import FormControlLabel from "@mui/material/FormControlLabel";
import Paper from "@mui/material/Paper";
import Table from "@mui/material/Table";
import TableBody from "@mui/material/TableBody";
import TableCell from "@mui/material/TableCell";
import TableHead from "@mui/material/TableHead";
import TableRow from "@mui/material/TableRow";
import Dialog from "@mui/material/Dialog";
import DialogActions from "@mui/material/DialogActions";
import DialogContent from "@mui/material/DialogContent";
import DialogTitle from "@mui/material/DialogTitle";
import TextField from "@mui/material/TextField";
import Switch from "@mui/material/Switch";
import Typography from "@mui/material/Typography";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { useSearchParams } from "react-router";
import { call, client, type Job, type Schemas } from "../api/client";
import {
  ErrorAlert,
  JobIdLink,
  JobText,
  Link,
  Loaded,
  LogLink,
  Muted,
  PageTitle,
  SectionTitle,
  StateChip,
} from "../components/common";
import { CheckButton, useConfigEdit } from "../components/configEdit";
import { CalibrateButton } from "../components/XesCalibrate";
import { launchToast } from "../components/jobLaunch";
import { useNotify } from "../components/notify";
import { fmtTime } from "../format";
import { useWho } from "../who";

type Detail = Schemas["XesCalibrationJob"];
type Roi = Schemas["XesCalibrationRoi"];

const runOf = (job: Job) => Number(job.target.split(":")[1]);
const options = (job: Job) =>
  (job.inputs.calibrate ?? {}) as { find_rois?: boolean; element?: string };

// What each diagnostic image shows, in the order they are worth looking at
const IMAGES: [string, string, string][] = [
  [
    "previous",
    "Previous crystals on this run",
    "The calibration it started from, drawn on this run's sum: each box should still sit on its streak.",
  ],
  ["rois", "Crystals found", "What xes find-rois found in this run."],
  ["calibration", "Line fits", "Each crystal's fit to the reference lines."],
  ["spectra", "Calibrated spectra", "The run's spectra with this calibration."],
];

// A crystal that moved this many rows or more is worth a look
const DRIFT_ROWS = 2;

function moved(roi: Roi) {
  if (roi.shift_y == null) return <Muted>new</Muted>;
  const big = Math.abs(roi.shift_y) >= DRIFT_ROWS;
  const text = `${roi.shift_y >= 0 ? "+" : ""}${roi.shift_y} rows`;
  return big ? (
    <Typography component="span" color="warning.main" sx={{ fontSize: "inherit" }}>
      {text}
    </Typography>
  ) : (
    <Muted>{text}</Muted>
  );
}

function Crystals({ detail }: { detail: Detail }) {
  if (!detail.rois.length) return null;
  // Refitted crystals are where the previous ones were: no movement to show
  const compare = detail.find_rois && detail.previous != null;
  return (
    <Box sx={{ overflowX: "auto", mb: 2 }}>
      <Table size="small">
        <TableHead>
          <TableRow>
            <TableCell>Crystal</TableCell>
            <TableCell>Line</TableCell>
            <TableCell>Rows</TableCell>
            <TableCell>Columns</TableCell>
            <TableCell>Result</TableCell>
            <TableCell>Reflection</TableCell>
            <TableCell align="right">FWHM (eV)</TableCell>
            {compare && <TableCell>Since the previous one</TableCell>}
          </TableRow>
        </TableHead>
        <TableBody>
          {detail.rois.map((r) => (
            <TableRow key={r.name}>
              <TableCell>
                <code>{r.name}</code>
              </TableCell>
              <TableCell>
                {r.element} {r.emission === "Ka" ? "Kα" : "Kβ"}
              </TableCell>
              <TableCell>
                {r.y[0]}–{r.y[1]}
              </TableCell>
              <TableCell>
                {r.x[0]}–{r.x[1]}
              </TableCell>
              <TableCell>
                {!r.enabled ? (
                  <StateChip state="failed" label="left out" title={r.note ?? undefined} />
                ) : r.calibrated ? (
                  <StateChip state="done" label="calibrated" title={r.method ?? undefined} />
                ) : (
                  <StateChip state="stale" label="not calibrated" />
                )}
                {r.note && <Muted> {r.note}</Muted>}
              </TableCell>
              <TableCell>{r.reflection ?? ""}</TableCell>
              <TableCell align="right">{r.fwhm_ev?.toFixed(2) ?? ""}</TableCell>
              {compare && (
                <TableCell>
                  {moved(r)}
                  {r.previous && r.previous !== r.name && <Muted> (was {r.previous})</Muted>}
                </TableCell>
              )}
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </Box>
  );
}

function Images({ detail }: { detail: Detail }) {
  const shown = IMAGES.filter(([name]) => detail.images.includes(name));
  if (!shown.length) return null;
  return (
    <Box
      sx={{
        display: "grid",
        gridTemplateColumns: "repeat(auto-fill, minmax(min(100%, 520px), 1fr))",
        gap: 2,
        mb: 2,
      }}
    >
      {shown.map(([name, title, about]) => {
        const src = `/api/xes/calibrations/${detail.job.id}/images/${name}`;
        return (
          <Box key={name}>
            <Typography sx={{ fontWeight: 600 }}>{title}</Typography>
            <Typography variant="body2" color="text.secondary" sx={{ mb: 0.5 }}>
              {about}
            </Typography>
            <a href={src} target="_blank" rel="noreferrer" title="Open full size">
              <Box
                component="img"
                src={src}
                alt={title}
                sx={{
                  width: "100%",
                  border: 1,
                  borderColor: "divider",
                  borderRadius: 1,
                  bgcolor: "#fff",
                }}
              />
            </a>
          </Box>
        );
      })}
    </Box>
  );
}

/** `end`: where it stops by default, before the next calibration in use. */
function ApplyForm({
  detail,
  baseHash,
  end: defaultEnd,
}: {
  detail: Detail;
  baseHash: string;
  end: number | null;
}) {
  const [start, setStart] = useState(String(detail.run));
  const [end, setEnd] = useState(defaultEnd == null ? "" : String(defaultEnd));
  const edit = useConfigEdit();
  return (
    <>
      <Box
        component="form"
        onSubmit={(e) => {
          e.preventDefault();
          edit.check(() =>
            call(
              client.POST("/api/xes/calibrations/{job_id}/apply/preview", {
                params: { path: { job_id: detail.job.id } },
                body: {
                  base_hash: baseHash,
                  start: Number(start),
                  end: end.trim() ? Number(end) : null,
                },
              }),
            ),
          );
        }}
      >
        <ErrorAlert error={edit.error} title="Not applied." />
        <Box sx={{ display: "flex", gap: 1, flexWrap: "wrap", alignItems: "flex-start" }}>
          <TextField
            label="From run"
            required
            value={start}
            onChange={(e) => setStart(e.target.value)}
            slotProps={{ htmlInput: { inputMode: "numeric", pattern: "[0-9]+" } }}
            sx={{ width: 120 }}
          />
          <TextField
            label="To run"
            helperText="blank: onwards"
            value={end}
            onChange={(e) => setEnd(e.target.value)}
            slotProps={{ htmlInput: { inputMode: "numeric", pattern: "[0-9]*" } }}
            sx={{ width: 120 }}
          />
          <CheckButton checking={edit.checking} />
        </Box>
      </Box>
      {edit.dialog}
    </>
  );
}

/** Make another calibration from a run: `findRois` finds the crystals afresh. */
function CalibrateAgain({
  run,
  element,
  findRois,
  children,
}: {
  run: number;
  element: string;
  findRois: boolean;
  children: ReactNode;
}) {
  const [, setParams] = useSearchParams();
  const { who } = useWho();
  const notify = useNotify();
  const queryClient = useQueryClient();
  const start = useMutation({
    mutationFn: () =>
      call(
        client.POST("/api/xes/calibrate", {
          body: { run, element, find_rois: findRois, who },
        }),
      ),
    onSuccess: (r) => {
      notify(launchToast([[`run:${run}`, r.outcome]])?.message ?? <JobText text={r.outcome} />);
      queryClient.invalidateQueries();
      if (r.job_id != null) setParams({ job: String(r.job_id) });
    },
  });
  return (
    <Button color="inherit" disabled={start.isPending} onClick={() => start.mutate()}>
      {children}
    </Button>
  );
}

function Calibration({
  jobId,
  baseHash,
  xesNow,
  applyEnd,
  excluded,
}: {
  jobId: number;
  baseHash: string;
  xesNow: string | null;
  applyEnd: number | null;
  /** The mark that stops XES for its run: it can't be made again or used. */
  excluded: string | null;
}) {
  const detail = useQuery({
    queryKey: ["xes-calibration", jobId],
    queryFn: () =>
      call(client.GET("/api/xes/calibrations/{job_id}", { params: { path: { job_id: jobId } } })),
  });
  return (
    <Loaded query={detail}>
      {(d) => {
        const done = d.job.state === "done";
        return (
          <Paper variant="outlined" sx={{ p: 2, mb: 2 }}>
            <Box sx={{ display: "flex", gap: 1, alignItems: "center", flexWrap: "wrap", mb: 1 }}>
              <Typography variant="h2" sx={{ m: 0 }}>
                From <Link to={`/runs/${d.run}`}>run {d.run}</Link>
              </Typography>
              {d.older_xes ? (
                <StateChip state="stale" title={`Made with xes ${d.xes_version}, now ${xesNow}`} />
              ) : (
                <StateChip state={d.job.state} />
              )}
              <Muted>
                job <JobIdLink jobId={d.job.id} /> · {fmtTime(d.job.created_at)}
                {d.job.requested_by && ` by ${d.job.requested_by}`} ·{" "}
                {d.find_rois
                  ? `crystals found afresh (${d.element})`
                  : "previous crystals refitted"}
                {d.xes_version && ` · xes ${d.xes_version}`}
              </Muted>
              <LogLink jobId={d.job.id} />
              <Box sx={{ flexGrow: 1 }} />
              {d.job.dropped_at == null && <DropButton detail={d} baseHash={baseHash} />}
            </Box>
            {d.job.dropped_at != null && (
              <Alert severity="info" sx={{ mb: 1 }} action={<BringBack jobId={d.job.id} />}>
                Dropped {fmtTime(d.job.dropped_at)}
                {d.job.dropped_by && ` by ${d.job.dropped_by}`}: it is left off the foil runs.
              </Alert>
            )}
            {d.job.message && d.job.state !== "done" && (
              <Alert severity={d.job.state === "failed" ? "error" : "info"} sx={{ mb: 1 }}>
                {d.job.message}
              </Alert>
            )}
            {d.error && <Alert severity="error">{d.error}</Alert>}
            {excluded && (
              <Alert severity="warning" sx={{ mb: 1 }}>
                Run {d.run} is marked <b>{excluded}</b>: it can't be calibrated again, and this
                calibration can't be used for any more runs.
                {d.applied.length > 0 && " Drop it to stop using it."}
              </Alert>
            )}
            {d.older_xes && !excluded && (
              <Alert
                severity="warning"
                sx={{ mb: 1 }}
                action={
                  <CalibrateAgain run={d.run} element={d.element} findRois={d.find_rois}>
                    Calibrate again
                  </CalibrateAgain>
                }
              >
                Made with xes {d.xes_version}, not the current xes {xesNow}. Calibrate again to see
                whether the new version calibrates it differently.
              </Alert>
            )}
            <Typography variant="body2" sx={{ mb: 1 }}>
              Started from{" "}
              {d.previous ? <code>{d.previous}</code> : <Muted>no previous calibration</Muted>}
            </Typography>
            {d.offset_rows != null && d.offset_rows !== 0 && (
              <Typography sx={{ mb: 1 }}>
                The crystals have moved{" "}
                <b>
                  {d.offset_rows > 0 ? "+" : ""}
                  {d.offset_rows} rows
                </b>{" "}
                since the previous calibration.
              </Typography>
            )}
            {d.lost.length > 0 && (
              <Alert
                severity="warning"
                sx={{ mb: 1 }}
                action={
                  !d.find_rois &&
                  !excluded && (
                    <CalibrateAgain run={d.run} element={d.element} findRois>
                      Find them again
                    </CalibrateAgain>
                  )
                }
              >
                {d.lost.length} crystals the previous calibration had calibrated aren't calibrated
                here: {d.lost.join(", ")}.
                {!d.find_rois &&
                  " If the previous crystals' boxes no longer sit on their streaks below, they have moved: find them again."}
              </Alert>
            )}
            <Crystals detail={d} />
            <Images detail={d} />
            {!done && !d.images.length && (
              <Typography sx={{ mb: 1 }}>
                <Muted>Its plots appear here as the job writes them.</Muted>
              </Typography>
            )}
            {done && d.job.dropped_at == null && (!excluded || d.applied.length > 0) && (
              <>
                <Typography variant="h3" sx={{ mt: 2, mb: 1 }}>
                  Use it
                </Typography>
                {d.applied.length > 0 && (
                  <Typography sx={{ mb: 1 }}>
                    In use for runs <b>{d.applied.join(", ")}</b>.
                  </Typography>
                )}
                {!excluded && (
                  <>
                    <Typography color="text.secondary" sx={{ mb: 1.5 }}>
                      Ranges it overlaps are cut back to make room. You will see which XES results
                      that makes stale before anything is saved.
                    </Typography>
                    <ApplyForm
                      key={`${d.job.id}-${applyEnd}`}
                      detail={d}
                      baseHash={baseHash}
                      end={applyEnd}
                    />
                  </>
                )}
              </>
            )}
          </Paper>
        );
      }}
    </Loaded>
  );
}

type Page = Schemas["XesCalibrations"];
type Foil = Schemas["XesFoilRun"];

/** The foil run a calibration job was made from. */
function foilOf(page: Page, jobId: number): Foil | undefined {
  const job = page.jobs.find((j) => j.id === jobId);
  return job && page.foils.find((f) => f.run === runOf(job));
}

/** Where a calibration of this job's run stops by default (null: onwards). */
function applyEnd(page: Page, jobId: number): number | null {
  return foilOf(page, jobId)?.apply_end ?? null;
}

/**
 * The foil runs the calibration table's stale entries were made from (in the
 * table's order, deduped), with the first one's options: the "Recalibrate
 * stale" button runs one on each, with one dialog's options. Only a run's
 * latest calibration counts: a newer one made with the current xes means the
 * run needs no new one, whatever its older table entries say.
 */
function staleTargets(p: Page): {
  runs: number[];
  initial?: { find_rois?: boolean; element?: string };
} {
  const byId = new Map(p.jobs.map((j) => [j.id, j]));
  // Each run's newest non-dropped calibration (jobs are newest first):
  // whether it was made with the current xes (an undone one doesn't prove it)
  const upToDate = new Map<number, boolean>();
  for (const j of p.jobs) {
    const run = runOf(j);
    if (upToDate.has(run) || j.dropped_at != null) continue;
    upToDate.set(run, p.made_with[j.id] === p.xes_version);
  }
  const runs: number[] = [];
  let initial: { find_rois?: boolean; element?: string } | undefined;
  for (const t of p.table) {
    if (!t.older_xes || t.job_id == null) continue;
    const job = byId.get(t.job_id);
    if (job == null) continue;
    const run = runOf(job);
    if (upToDate.get(run)) continue;
    if (!runs.includes(run)) runs.push(run);
    initial ??= options(job);
  }
  return { runs, initial };
}

// A foil run marked bad: a half-height row, struck through and grey
const EXCLUDED_ROW = {
  "& > td": {
    py: 0,
    fontSize: "0.75rem",
    lineHeight: 1.4,
    whiteSpace: "nowrap",
    textDecoration: "line-through",
    color: "text.disabled",
    // Links and state chips too: grey, not their colours
    filter: "grayscale(1)",
    opacity: 0.7,
  },
  "& a": { color: "inherit" },

  "& .MuiChip-root": { height: 15, fontSize: "0.65rem" },
  "& .MuiChip-label": { px: 0.75 },
  "& .MuiButton-root": { py: 0, minHeight: 0 },
};

function useDrop(jobId: number, dropped: boolean, onDone?: () => void) {
  const { who } = useWho();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () =>
      call(
        client.POST("/api/xes/calibrations/{job_id}/drop", {
          params: { path: { job_id: jobId } },
          body: { who, dropped },
        }),
      ),
    onSuccess: () => {
      queryClient.invalidateQueries();
      onDone?.();
    },
  });
}

function BringBack({ jobId }: { jobId: number }) {
  const back = useDrop(jobId, false);
  return (
    <Button color="inherit" disabled={back.isPending} onClick={() => back.mutate()}>
      Bring back
    </Button>
  );
}

/**
 * Drop a calibration from the foil runs. One in use is taken out of use first,
 * through the usual config preview (the calibration before it carries on over
 * its runs); it is dropped once that is saved.
 */
function DropButton({ detail, baseHash }: { detail: Detail; baseHash: string }) {
  const [, setParams] = useSearchParams();
  const [asking, setAsking] = useState(false);
  const drop = useDrop(detail.job.id, true, () => {
    setAsking(false);
    setParams({});
  });
  const edit = useConfigEdit(() => drop.mutate());
  const inUse = detail.applied.length > 0;
  return (
    <>
      <Button color="error" onClick={() => setAsking(true)}>
        Drop this calibration
      </Button>
      <Dialog open={asking} onClose={() => setAsking(false)} maxWidth="sm" fullWidth>
        <DialogTitle>Drop the calibration from run {detail.run}?</DialogTitle>
        <DialogContent dividers>
          <ErrorAlert error={edit.error ?? drop.error} title="Not dropped." />
          {inUse ? (
            <Typography>
              It is in use for runs <b>{detail.applied.join(", ")}</b>. Remove it from the
              calibrations in use first: the calibration before it will carry on over those runs.
              You will see which XES results that makes stale before anything is saved.
            </Typography>
          ) : (
            <Typography>It is left off the foil runs, but kept: you can bring it back.</Typography>
          )}
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setAsking(false)}>Cancel</Button>
          {inUse ? (
            <Button
              variant="contained"
              color="error"
              disabled={edit.checking}
              onClick={() =>
                edit.check(() =>
                  call(
                    client.POST("/api/xes/calibrations/{job_id}/drop/preview", {
                      params: { path: { job_id: detail.job.id } },
                      body: { base_hash: baseHash },
                    }),
                  ),
                )
              }
            >
              {edit.checking ? "Checking…" : "Remove from in use…"}
            </Button>
          ) : (
            <Button
              variant="contained"
              color="error"
              disabled={drop.isPending}
              onClick={() => drop.mutate()}
            >
              Drop
            </Button>
          )}
        </DialogActions>
      </Dialog>
      {edit.dialog}
    </>
  );
}

function FoilRunCell({ foil, rows = 1 }: { foil: Foil; rows?: number }) {
  return (
    <TableCell rowSpan={rows}>
      <Link to={`/runs/${foil.run}`}>{foil.run}</Link>
      {foil.excluded && <Muted> · marked {foil.excluded}</Muted>}
      {!foil.foil && (
        <Muted>
          {foil.excluded ? " · " : <br />}
          not tagged Foil
        </Muted>
      )}
    </TableCell>
  );
}

/**
 * Each foil run with its calibrations, newest first. Rows made with an older
 * xes, superseded by a newer one of the same run, are hidden behind a toggle.
 */
function FoilRuns({ page: p, selected }: { page: Page; selected: number | undefined }) {
  const [, setParams] = useSearchParams();
  const [showOld, setShowOld] = useState(false);
  const [showDropped, setShowDropped] = useState(false);
  const [replacements, setReplacements] = useState<Record<number, number>>({});
  const edit = useConfigEdit(() => setReplacements({}));
  const dropped = p.jobs.filter((j) => j.dropped_at != null);
  const byId = new Map(p.jobs.map((j) => [j.id, j]));
  const older = (j: Job) => {
    const made = p.made_with[String(j.id)];
    return Boolean(made && p.xes_version && made !== p.xes_version);
  };
  const all = (f: Foil) => f.jobs.flatMap((id) => byId.get(id) ?? []);
  const inUse = new Set(p.table.map((row) => row.job_id));
  const canReplace = (f: Foil, j: Job) =>
    !inUse.has(j.id) && !f.excluded && j.state === "done" && j.dropped_at == null;
  const jobIds = p.foils.flatMap((f) =>
    all(f)
      .filter((j) => replacements[f.run] === j.id && canReplace(f, j))
      .map((j) => j.id),
  );
  const visible = (f: Foil) => {
    const jobs = all(f);
    // An older xes, with a newer one of the run's after it: hidden
    return showOld ? jobs : jobs.filter((j, i) => i === 0 || !older(j));
  };
  const checkable = p.foils.flatMap((f) => {
    const jobs = visible(f).filter((j) => canReplace(f, j));
    const checkedJob = jobs.find((j) => j.id === replacements[f.run]);
    const job = checkedJob ?? jobs[0];
    return job ? [{ run: f.run, jobId: job.id, checked: checkedJob !== undefined }] : [];
  });
  const checkedCount = checkable.filter((row) => row.checked).length;
  const allChecked = checkedCount > 0 && checkedCount === checkable.length;
  const oldCount = p.foils.reduce(
    (n, f) => n + all(f).filter((j, i) => i > 0 && older(j)).length,
    0,
  );
  const { runs: staleRuns, initial: staleInitial } = staleTargets(p);
  const title = (
    <SectionTitle
      right={
        oldCount > 0 || dropped.length > 0 || staleRuns.length > 0 ? (
          <Box
            sx={{
              display: "flex",
              flexWrap: "wrap",
              alignItems: "center",
              justifyContent: "flex-end",
              gap: 1,
            }}
          >
            {dropped.length > 0 && (
              <FormControlLabel
                control={
                  <Switch
                    size="small"
                    checked={showDropped}
                    onChange={(e) => setShowDropped(e.target.checked)}
                  />
                }
                label={`Show ${dropped.length} dropped`}
              />
            )}
            {oldCount > 0 && (
              <FormControlLabel
                control={
                  <Switch
                    size="small"
                    checked={showOld}
                    onChange={(e) => setShowOld(e.target.checked)}
                  />
                }
                label={`Show old calibrations (${oldCount})`}
              />
            )}
            {staleRuns.length > 0 && (
              <CalibrateButton
                runs={staleRuns}
                initial={staleInitial}
                variant="outlined"
                size="small"
                label="Recalibrate stale"
              />
            )}
          </Box>
        ) : undefined
      }
    >
      Foil runs
    </SectionTitle>
  );
  const droppedTable = showDropped && dropped.length > 0 && <DroppedCalibrations jobs={dropped} />;
  if (!p.foils.length) {
    return (
      <>
        {title}
        <Typography sx={{ mb: 2 }}>
          <Muted>No runs are tagged Foil yet.</Muted>
        </Typography>
        {droppedTable}
      </>
    );
  }
  return (
    <>
      {title}
      <Table size="small" sx={{ mb: 2 }}>
        <TableHead>
          <TableRow>
            <TableCell padding="checkbox">
              <FormControlLabel
                sx={{ m: 0, whiteSpace: "nowrap" }}
                label="Check all"
                control={
                  <Checkbox
                    size="small"
                    checked={allChecked}
                    indeterminate={checkedCount > 0 && !allChecked}
                    disabled={!checkable.length || edit.checking}
                    onChange={(_, checked) => {
                      setReplacements((current) => {
                        const next = { ...current };
                        for (const row of checkable) {
                          if (checked) next[row.run] = row.jobId;
                          else if (row.checked) delete next[row.run];
                        }
                        return next;
                      });
                    }}
                  />
                }
              />
            </TableCell>
            <TableCell>Run</TableCell>
            <TableCell>Job</TableCell>
            <TableCell>State</TableCell>
            <TableCell>Crystals</TableCell>
            <TableCell>Made</TableCell>
            <TableCell>xes</TableCell>
            <TableCell>In use for</TableCell>
            <TableCell />
          </TableRow>
        </TableHead>
        <TableBody>
          {p.foils.map((f) => {
            const jobs = visible(f);
            const action = (
              // Its dialog is a portal, whose clicks still reach the row in React
              <TableCell
                rowSpan={Math.max(jobs.length, 1)}
                align="right"
                onClick={(e) => e.stopPropagation()}
              >
                {!f.excluded && (
                  <CalibrateButton
                    run={f.run}
                    // Prefill the options from the last calibration of this run
                    initial={jobs.length ? options(jobs[0]) : undefined}
                    variant={jobs.length ? "outlined" : "contained"}
                    label={jobs.length ? "Calibrate again" : "Calibrate"}
                    size="small"
                  />
                )}
              </TableCell>
            );
            const rowSx = f.excluded ? EXCLUDED_ROW : {};
            if (!jobs.length) {
              return (
                <TableRow key={f.run} sx={rowSx}>
                  <TableCell padding="checkbox" />
                  <FoilRunCell foil={f} />
                  <TableCell colSpan={6}>
                    <Muted>Not calibrated</Muted>
                  </TableCell>
                  {action}
                </TableRow>
              );
            }
            return jobs.map((j, i) => {
              const o = options(j);
              const uses = p.table.filter((t) => t.job_id === j.id).map((t) => t.range);
              const stats = j.stats as { calibrated?: number; crystals?: number } | null;
              const made = p.made_with[String(j.id)];
              const olderXes = older(j);
              return (
                <TableRow
                  key={j.id}
                  hover
                  selected={j.id === selected}
                  onClick={() => setParams({ job: String(j.id) })}
                  sx={{ cursor: "pointer", verticalAlign: "top", ...rowSx }}
                >
                  <TableCell padding="checkbox" onClick={(e) => e.stopPropagation()}>
                    {canReplace(f, j) && (
                      <Checkbox
                        size="small"
                        checked={replacements[f.run] === j.id}
                        disabled={edit.checking}
                        onChange={(_, checked) => {
                          setReplacements((current) => {
                            const next = { ...current };
                            if (checked) next[f.run] = j.id;
                            else delete next[f.run];
                            return next;
                          });
                        }}
                        slotProps={{
                          input: {
                            "aria-label": `Select calibration job ${j.id} for run ${f.run}`,
                          },
                        }}
                      />
                    )}
                  </TableCell>
                  {i === 0 && <FoilRunCell foil={f} rows={jobs.length} />}
                  <TableCell>
                    <JobIdLink jobId={j.id} onClick={(e) => e.stopPropagation()} />
                  </TableCell>
                  <TableCell>
                    {olderXes ? (
                      <StateChip
                        state="stale"
                        title={`Made with xes ${made}, now ${p.xes_version}`}
                      />
                    ) : (
                      <StateChip state={j.state} />
                    )}
                  </TableCell>
                  <TableCell>
                    {stats?.calibrated != null &&
                      `${stats.calibrated} of ${stats.crystals} calibrated · `}
                    <Muted>{o.find_rois ? `found afresh (${o.element})` : "refitted"}</Muted>
                  </TableCell>
                  <TableCell>
                    {fmtTime(j.created_at)}
                    {j.requested_by && <Muted> by {j.requested_by}</Muted>}
                  </TableCell>
                  <TableCell>
                    {olderXes ? (
                      <Typography
                        component="span"
                        color="warning"
                        title={`Not the current xes (${p.xes_version})`}
                        sx={{ fontSize: "inherit" }}
                      >
                        {made}
                      </Typography>
                    ) : (
                      made
                    )}
                  </TableCell>
                  <TableCell>{uses.join(", ")}</TableCell>
                  {i === 0 && action}
                </TableRow>
              );
            });
          })}
        </TableBody>
      </Table>
      <ErrorAlert error={edit.error} title="Could not preview calibration replacements." />
      <Box sx={{ display: "flex", justifyContent: "flex-end", mb: 2 }}>
        <Button
          variant="contained"
          disabled={jobIds.length === 0 || edit.checking}
          onClick={() =>
            edit.check(() =>
              call(
                client.POST("/api/xes/calibrations/replace/preview", {
                  body: { base_hash: p.base_hash, job_ids: jobIds },
                }),
              ),
            )
          }
        >
          Replace {jobIds.length} {jobIds.length === 1 ? "calibration" : "calibrations"}
        </Button>
      </Box>
      {edit.dialog}
      {droppedTable}
    </>
  );
}

function DroppedCalibrations({ jobs }: { jobs: Job[] }) {
  const [, setParams] = useSearchParams();
  return (
    <Table size="small" sx={{ mb: 2 }}>
      <TableBody>
        {jobs.map((j) => (
          <TableRow
            key={j.id}
            hover
            onClick={() => setParams({ job: String(j.id) })}
            sx={{ cursor: "pointer" }}
          >
            <TableCell>
              run {runOf(j)} · job <JobIdLink jobId={j.id} onClick={(e) => e.stopPropagation()} />
            </TableCell>
            <TableCell>
              <Muted>
                dropped {fmtTime(j.dropped_at)}
                {j.dropped_by && ` by ${j.dropped_by}`}
              </Muted>
            </TableCell>
            <TableCell align="right" onClick={(e) => e.stopPropagation()}>
              <BringBack jobId={j.id} />
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

export default function XesCalibration() {
  const [params] = useSearchParams();
  const page = useQuery({
    queryKey: ["xes-calibrations"],
    queryFn: () => call(client.GET("/api/xes/calibrations")),
  });
  return (
    <Loaded query={page}>
      {(p) => {
        const selected = Number(params.get("job")) || p.foils.find((f) => f.jobs.length)?.jobs[0];
        const older = p.table.filter((t) => t.older_xes);
        return (
          <>
            <PageTitle
              wide
              sub={
                <>
                  Calibrations made from reference foil runs (tagged <i>Foil</i>), and which runs
                  use each. Each one is used from its foil run up to the next one in use.
                </>
              }
            >
              XES calibration
            </PageTitle>
            {!p.enabled && (
              <Alert severity="info" sx={{ mb: 2 }}>
                XES is not enabled in the config (<code>xes.enabled</code>).
              </Alert>
            )}
            {older.length > 0 && (
              <Alert severity="warning" sx={{ mb: 2 }}>
                {older.length === 1 ? "Runs " : "Run ranges "}
                <b>{older.map((t) => t.range).join(", ")}</b> use{" "}
                {older.length === 1 ? "a calibration" : "calibrations"} made with an older xes than
                the current {p.xes_version}. Calibrations don't go stale on their own: calibrate
                their foil runs again (below) and apply the new ones where they differ.
              </Alert>
            )}
            <Box sx={{ mb: 2 }}>
              <CalibrateButton variant="outlined" label="Calibrate another run" />
            </Box>

            <SectionTitle>In use</SectionTitle>
            {p.table.length ? (
              <Table size="small" sx={{ mb: 1 }}>
                <TableHead>
                  <TableRow>
                    <TableCell sx={{ width: "10em" }}>Runs</TableCell>
                    <TableCell>Calibration</TableCell>
                  </TableRow>
                </TableHead>
                <TableBody>
                  {p.table.map((t) => (
                    <TableRow key={t.range}>
                      <TableCell>{t.range}</TableCell>
                      <TableCell>
                        {t.job_id != null && (
                          <>
                            job <JobIdLink jobId={t.job_id} /> ·{" "}
                          </>
                        )}
                        {t.job_id == null ? (
                          <code>{t.path}</code>
                        ) : (
                          <Link to={`/xes?job=${t.job_id}`}>
                            <code>{t.path}</code>
                          </Link>
                        )}
                        {t.xes_version && (
                          <>
                            {" "}
                            {t.older_xes ? (
                              <StateChip
                                state="stale"
                                label={`xes ${t.xes_version}`}
                                title={`Made with xes ${t.xes_version}; now ${p.xes_version}`}
                              />
                            ) : (
                              <Muted>· xes {t.xes_version}</Muted>
                            )}
                          </>
                        )}
                        {!t.exists && (
                          <Typography component="span" color="error" sx={{ fontSize: "inherit" }}>
                            {" "}
                            · file not found
                          </Typography>
                        )}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            ) : (
              <Typography sx={{ mb: 1 }}>
                <Muted>None: no run gets XES spectra.</Muted>
              </Typography>
            )}
            <Typography variant="body2" sx={{ mb: 2 }}>
              <Link to="/config/ranges/xes_calibration">Edit the table by hand</Link>
            </Typography>

            <FoilRuns page={p} selected={selected} />
            {selected != null && (
              <Calibration
                jobId={selected}
                baseHash={p.base_hash}
                xesNow={p.xes_version}
                applyEnd={applyEnd(p, selected)}
                excluded={foilOf(p, selected)?.excluded ?? null}
              />
            )}
          </>
        );
      }}
    </Loaded>
  );
}
