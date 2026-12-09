import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import Menu from "@mui/material/Menu";
import MenuItem from "@mui/material/MenuItem";
import Paper from "@mui/material/Paper";
import Table from "@mui/material/Table";
import TableBody from "@mui/material/TableBody";
import TableCell from "@mui/material/TableCell";
import TableHead from "@mui/material/TableHead";
import TableRow from "@mui/material/TableRow";
import Typography from "@mui/material/Typography";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link as RouterLink, useParams } from "react-router";
import { call, client } from "../api/client";
import { useRunsLocked } from "../api/queries";
import { useSampleDisplays } from "../api/samples";
import {
  ErrorAlert,
  JobIdLink,
  Link,
  Loaded,
  Mono,
  Muted,
  PageTitle,
  DatasetLinks,
  SectionTitle,
  StateChip,
} from "../components/common";
import { JobTable } from "../components/JobTable";
import { SuggestionChip } from "../components/Suggestion";
import { TagChips } from "../components/TagsInput";
import { useQueue } from "../components/useQueue";
import { CalibrateButton, isFoil } from "../components/XesCalibrate";
import { XesSpectra } from "../components/XesSpectra";
import { fmtTime } from "../format";
import { useWho } from "../who";

export default function RunDetail() {
  const run = Number(useParams().run);
  const detail = useQuery({
    queryKey: ["run", run],
    queryFn: () => call(client.GET("/api/runs/{run}", { params: { path: { run } } })),
  });
  const { sampleLabel } = useSampleDisplays();
  const { queue, pending, error } = useQueue();
  const [approachAnchor, setApproachAnchor] = useState<HTMLElement | null>(null);
  const { who } = useWho();
  const queryClient = useQueryClient();
  const locked = useRunsLocked();
  const assign = useMutation({
    mutationFn: (sample: string) =>
      call(client.POST("/api/annotate", { body: { runs: String(run), sample, who } })),
    onSuccess: () => queryClient.invalidateQueries(),
  });

  return (
    <Loaded query={detail}>
      {(d) => {
        const r = d.run;
        const target = `run:${r.run}`;
        const latestChar = d.characterise_jobs[0];
        return (
          <>
            <PageTitle>Run {r.run}</PageTitle>
            <ErrorAlert error={error ?? assign.error} />
            <Paper variant="outlined" sx={{ p: 2, mb: 2 }}>
              <Box sx={{ display: "flex", gap: 1, flexWrap: "wrap", alignItems: "center", mb: 1 }}>
                {r.ready_at ? (
                  <StateChip state="ready" label={`ready ${fmtTime(r.ready_at)}`} />
                ) : (
                  <StateChip state="arriving" />
                )}
                {r.confirmed_at && (
                  <StateChip
                    state="confirmed"
                    label={`confirmed ${fmtTime(r.confirmed_at)} by ${r.confirmed_by ?? "?"}`}
                  />
                )}
                {r.bad && (
                  <StateChip
                    state={r.mark === "frozen" ? "frozen" : r.mark === "hidden" ? "hidden" : "bad"}
                    label={`marked ${r.mark ?? "bad"}`}
                  />
                )}
                {d.integrations.length <= 1 && (
                  <>
                    <StateChip
                      state={d.integrate.status}
                      label={`integrate: ${d.integrate.status}`}
                    />
                    <Muted>{d.integrate.detail}</Muted>
                  </>
                )}
              </Box>
              {d.integrations.length > 1 && (
                <Box sx={{ mb: 1 }}>
                  {d.integrations.map((i) => (
                    <Box
                      key={i.state.target}
                      sx={{ display: "flex", gap: 1, alignItems: "center" }}
                    >
                      <StateChip
                        state={i.state.status}
                        label={`integrate ${i.label ?? i.approach}: ${i.state.status}`}
                      />
                      <Muted>{i.state.detail}</Muted>
                      <Muted>
                        wanted by <DatasetLinks names={i.demanded_by} />
                      </Muted>
                    </Box>
                  ))}
                </Box>
              )}
              <Typography sx={{ mb: 1 }}>
                Datasets:{" "}
                {d.datasets.length ? (
                  d.datasets.map((ds, i) => (
                    <span key={ds.name}>
                      {i > 0 && ", "}
                      <Link to={`/datasets/${encodeURIComponent(ds.name)}`}>{ds.name}</Link>
                      {ds.integrate && <Muted> ({ds.integrate})</Muted>}
                    </span>
                  ))
                ) : (
                  <Muted>none match this run</Muted>
                )}
              </Typography>
              <Typography sx={{ mb: 1 }}>
                Sample <b>{sampleLabel(r.sample, d.plan?.sample.name) || "—"}</b> · chip{" "}
                <b>{r.chip ?? "—"}</b> · tags <TagChips tags={r.tags} />
                {r.notes && ` · ${r.notes}`}
              </Typography>
              {d.problems.length > 0 && (
                <Typography sx={{ mb: 1 }}>
                  <StateChip state="failed" label="cannot process" /> {d.problems.join("; ")}
                </Typography>
              )}
              <Box sx={{ display: "flex", gap: 1, flexWrap: "wrap" }}>
                {d.plan &&
                  d.integrations.map((i) => (
                    <Button
                      key={i.state.target}
                      variant="outlined"
                      onClick={() =>
                        queue({
                          kind: "resubmit",
                          stage: "integrate",
                          targets: [i.state.target],
                          force: i.state.status === "current",
                        })
                      }
                    >
                      {i.state.status === "current"
                        ? "Rerun integrate"
                        : "Queue integrate with current inputs"}
                      {d.integrations.length > 1 && ` (${i.label ?? i.approach})`}
                    </Button>
                  ))}
                {d.plan && (
                  <>
                    <Button
                      id="run-integrate-approach-button"
                      variant="outlined"
                      aria-haspopup="menu"
                      aria-expanded={Boolean(approachAnchor)}
                      aria-controls={approachAnchor ? "run-integrate-approach-menu" : undefined}
                      disabled={pending}
                      onClick={(event) => setApproachAnchor(event.currentTarget)}
                    >
                      Launch integrate approach…
                    </Button>
                    <Menu
                      anchorEl={approachAnchor}
                      open={Boolean(approachAnchor)}
                      onClose={() => setApproachAnchor(null)}
                      slotProps={{
                        list: {
                          id: "run-integrate-approach-menu",
                          "aria-labelledby": "run-integrate-approach-button",
                        },
                      }}
                    >
                      {d.integrate_approaches.map((approach) => (
                        <MenuItem
                          key={approach}
                          onClick={() => {
                            setApproachAnchor(null);
                            queue({
                              kind: "resubmit",
                              stage: "integrate",
                              targets: [`${target}@${approach}`],
                              force: true,
                            });
                          }}
                        >
                          {approach}
                        </MenuItem>
                      ))}
                    </Menu>
                  </>
                )}
                {d.has_images && (
                  <Button variant="outlined" component={RouterLink} to={`/runs/${r.run}/images/1`}>
                    View images
                  </Button>
                )}
              </Box>
            </Paper>

            {(d.characterise_jobs.length > 0 || (d.characterise_enabled && !r.sample)) && (
              <>
                <SectionTitle>Characterise</SectionTitle>
                <Box
                  sx={{ display: "flex", gap: 1, alignItems: "center", flexWrap: "wrap", mb: 1 }}
                >
                  {d.suggestion ? (
                    <>
                      <SuggestionChip
                        suggestion={d.suggestion}
                        sampleName={sampleLabel(d.suggestion.sample)}
                      />
                      <Muted>{d.suggestion.summary}</Muted>
                    </>
                  ) : latestChar ? (
                    <>
                      <StateChip state={latestChar.state} />
                      <Muted>{latestChar.message ?? ""}</Muted>
                    </>
                  ) : (
                    <Muted>Not characterised yet.</Muted>
                  )}
                  {d.suggestion?.sample && !r.sample && !locked && (
                    <Button variant="outlined" onClick={() => assign.mutate(d.suggestion!.sample!)}>
                      Use {sampleLabel(d.suggestion.sample)}
                    </Button>
                  )}
                  {d.can_characterise && (
                    <Button
                      variant="outlined"
                      onClick={() =>
                        queue({
                          kind: "resubmit",
                          stage: "characterise",
                          targets: [target],
                          force: latestChar?.state === "done",
                        })
                      }
                    >
                      {latestChar?.state === "done" ? "Rerun characterise" : "Queue characterise"}
                    </Button>
                  )}
                </Box>
                {d.screen?.frames != null && d.screen.hits != null && (
                  <Typography variant="body2" sx={{ mb: 1 }}>
                    {d.screen.hits} of {d.screen.frames} frames are hits
                    {d.screen.hit_rate != null && ` (${(100 * d.screen.hit_rate).toFixed(1)}%)`}
                    {d.screen.quicken_version && <Muted> · {d.screen.quicken_version}</Muted>}
                  </Typography>
                )}
                <JobTable jobs={d.characterise_jobs} />
              </>
            )}

            {d.xes && (
              <>
                <SectionTitle>XES</SectionTitle>
                <Box
                  sx={{ display: "flex", gap: 1, alignItems: "center", flexWrap: "wrap", mb: 1 }}
                >
                  {d.xes.problems.length > 0 && <Muted>{d.xes.problems.join("; ")}</Muted>}
                </Box>
                {isFoil(r.tags) && (
                  <Box
                    sx={{ display: "flex", gap: 1, alignItems: "center", flexWrap: "wrap", mb: 1 }}
                  >
                    <CalibrateButton run={r.run} />
                    {d.xes.calibrations.map((c) => (
                      <span key={c.id}>
                        <Link to={`/xes?job=${c.id}`}>
                          <StateChip state={c.state} label={`calibration: ${c.state}`} />
                        </Link>{" "}
                        (job <JobIdLink jobId={c.id} />)
                      </span>
                    ))}
                  </Box>
                )}
                {d.xes.approaches.map((a) => {
                  const several = d.xes!.approaches.length > 1;
                  return (
                    <Box
                      key={a.approach}
                      sx={{
                        display: "flex",
                        gap: 1,
                        alignItems: "center",
                        flexWrap: "wrap",
                        mb: 1,
                      }}
                    >
                      <StateChip
                        state={a.state.status}
                        label={`xes${several ? ` ${a.approach}` : ""}: ${a.state.status}`}
                      />
                      <Muted>{a.state.detail}</Muted>
                      {d.xes!.problems.length === 0 && a.state.status !== "running" && (
                        <Button
                          variant="outlined"
                          onClick={() =>
                            queue({
                              kind: "resubmit",
                              stage: "xes",
                              targets: [a.state.target],
                              force: a.state.status === "current",
                            })
                          }
                        >
                          {a.state.status === "current" ? "Rerun XES" : "Queue XES"}
                          {several && ` (${a.approach})`}
                        </Button>
                      )}
                    </Box>
                  );
                })}
                {d.xes.latest_done ? (
                  <Paper variant="outlined" sx={{ p: 2, mb: 1 }}>
                    <XesSpectra jobId={d.xes.latest_done.id} />
                  </Paper>
                ) : (
                  <Typography sx={{ mb: 1 }}>
                    <Muted>No spectra yet.</Muted>
                  </Typography>
                )}
                <JobTable jobs={d.xes.jobs} />
              </>
            )}

            <SectionTitle>Files</SectionTitle>
            <Box sx={{ overflowX: "auto" }}>
              <Table>
                <TableHead>
                  <TableRow>
                    <TableCell>Path</TableCell>
                    <TableCell>Detector</TableCell>
                    <TableCell align="right">Size</TableCell>
                    <TableCell>Last change</TableCell>
                    <TableCell>Ready</TableCell>
                    <TableCell align="right">Frames</TableCell>
                    <TableCell>Check</TableCell>
                  </TableRow>
                </TableHead>
                <TableBody>
                  {d.files.map((f) => (
                    <TableRow key={f.path}>
                      <TableCell>{f.path}</TableCell>
                      <TableCell>{f.detector}</TableCell>
                      <TableCell align="right">{f.size.toLocaleString()}</TableCell>
                      <TableCell>{fmtTime(f.last_change)}</TableCell>
                      <TableCell>{fmtTime(f.ready_at)}</TableCell>
                      <TableCell align="right">
                        {f.n_frames ?? ""}
                        {f.expected_frames ? ` / ${f.expected_frames}` : ""}
                      </TableCell>
                      <TableCell>
                        <Muted>{f.check_error ?? ""}</Muted>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </Box>

            {d.context && (
              <>
                <SectionTitle>Resolved parameters</SectionTitle>
                <Mono>{JSON.stringify(d.context, null, 2)}</Mono>
              </>
            )}

            <SectionTitle>Integrate jobs</SectionTitle>
            <JobTable jobs={d.jobs} showStats />

            <SectionTitle>Annotation history</SectionTitle>
            <Table>
              <TableHead>
                <TableRow>
                  <TableCell>When</TableCell>
                  <TableCell>Who</TableCell>
                  <TableCell>Field</TableCell>
                  <TableCell>Old</TableCell>
                  <TableCell>New</TableCell>
                </TableRow>
              </TableHead>
              <TableBody>
                {d.log.map((l, i) => (
                  <TableRow key={i}>
                    <TableCell>{fmtTime(l.at)}</TableCell>
                    <TableCell>{l.who ?? ""}</TableCell>
                    <TableCell>{l.field}</TableCell>
                    <TableCell>
                      <Muted>{l.field === "sample" ? sampleLabel(l.old) : l.old}</Muted>
                    </TableCell>
                    <TableCell>{l.field === "sample" ? sampleLabel(l.new) : l.new}</TableCell>
                  </TableRow>
                ))}
                {!d.log.length && (
                  <TableRow>
                    <TableCell colSpan={5}>
                      <Muted>None</Muted>
                    </TableCell>
                  </TableRow>
                )}
              </TableBody>
            </Table>
          </>
        );
      }}
    </Loaded>
  );
}
