import Alert from "@mui/material/Alert";
import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import Paper from "@mui/material/Paper";
import Table from "@mui/material/Table";
import TableBody from "@mui/material/TableBody";
import TableCell from "@mui/material/TableCell";
import TableHead from "@mui/material/TableHead";
import TableRow from "@mui/material/TableRow";
import TextField from "@mui/material/TextField";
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

function ApplyForm({ detail, baseHash }: { detail: Detail; baseHash: string }) {
  const [start, setStart] = useState(String(detail.run));
  const [end, setEnd] = useState("");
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

/** Calibrate the same run again, finding the crystals afresh. */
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
}: {
  jobId: number;
  baseHash: string;
  xesNow: string | null;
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
            </Box>
            {d.job.message && d.job.state !== "done" && (
              <Alert severity={d.job.state === "failed" ? "error" : "info"} sx={{ mb: 1 }}>
                {d.job.message}
              </Alert>
            )}
            {d.error && <Alert severity="error">{d.error}</Alert>}
            {d.older_xes && (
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
                  !d.find_rois && (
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
            {done && (
              <>
                <Typography variant="h3" sx={{ mt: 2, mb: 1 }}>
                  Use it
                </Typography>
                {d.applied.length > 0 && (
                  <Typography sx={{ mb: 1 }}>
                    In use for runs <b>{d.applied.join(", ")}</b>.
                  </Typography>
                )}
                <Typography color="text.secondary" sx={{ mb: 1.5 }}>
                  Ranges it overlaps are cut back to make room. You will see which XES results that
                  makes stale before anything is saved.
                </Typography>
                <ApplyForm key={d.job.id} detail={d} baseHash={baseHash} />
              </>
            )}
          </Paper>
        );
      }}
    </Loaded>
  );
}

export default function XesCalibration() {
  const [params, setParams] = useSearchParams();
  const page = useQuery({
    queryKey: ["xes-calibrations"],
    queryFn: () => call(client.GET("/api/xes/calibrations")),
  });
  return (
    <Loaded query={page}>
      {(p) => {
        const selected = Number(params.get("job")) || p.jobs[0]?.id;
        const older = p.table.filter((t) => t.older_xes);
        return (
          <>
            <PageTitle
              sub={
                <>
                  Calibrations made from reference foil runs, and which runs use each. Start one
                  from a run tagged <i>Foil</i>, or here.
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
              <CalibrateButton variant="outlined" />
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

            <SectionTitle>Calibrations</SectionTitle>
            {p.jobs.length ? (
              <Table size="small" sx={{ mb: 2 }}>
                <TableHead>
                  <TableRow>
                    <TableCell>Job</TableCell>
                    <TableCell>Run</TableCell>
                    <TableCell>State</TableCell>
                    <TableCell>Crystals</TableCell>
                    <TableCell>Made</TableCell>
                    <TableCell>xes</TableCell>
                    <TableCell>In use for</TableCell>
                  </TableRow>
                </TableHead>
                <TableBody>
                  {p.jobs.map((j) => {
                    const o = options(j);
                    const uses = p.table.filter((t) => t.job_id === j.id).map((t) => t.range);
                    const made = p.made_with[String(j.id)];
                    const olderXes = Boolean(made && p.xes_version && made !== p.xes_version);
                    const stats = j.stats as { calibrated?: number; crystals?: number } | null;
                    return (
                      <TableRow
                        key={j.id}
                        hover
                        selected={j.id === selected}
                        onClick={() => setParams({ job: String(j.id) })}
                        sx={{ cursor: "pointer" }}
                      >
                        <TableCell>
                          <JobIdLink jobId={j.id} onClick={(e) => e.stopPropagation()} />
                        </TableCell>
                        <TableCell>{runOf(j)}</TableCell>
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
                      </TableRow>
                    );
                  })}
                </TableBody>
              </Table>
            ) : (
              <Typography sx={{ mb: 2 }}>
                <Muted>None made here yet.</Muted>
              </Typography>
            )}
            {selected != null && (
              <Calibration jobId={selected} baseHash={p.base_hash} xesNow={p.xes_version} />
            )}
          </>
        );
      }}
    </Loaded>
  );
}
