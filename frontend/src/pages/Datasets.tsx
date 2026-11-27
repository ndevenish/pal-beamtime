import ExpandLessIcon from "@mui/icons-material/ExpandLess";
import ExpandMoreIcon from "@mui/icons-material/ExpandMore";
import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import Collapse from "@mui/material/Collapse";
import IconButton from "@mui/material/IconButton";
import MuiLink from "@mui/material/Link";
import Paper from "@mui/material/Paper";
import Popover from "@mui/material/Popover";
import Table from "@mui/material/Table";
import TableBody from "@mui/material/TableBody";
import TableCell from "@mui/material/TableCell";
import TableHead from "@mui/material/TableHead";
import TableRow from "@mui/material/TableRow";
import Tooltip from "@mui/material/Tooltip";
import Typography from "@mui/material/Typography";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { call, client, type Schemas } from "../api/client";
import {
  ErrorAlert,
  Link,
  Loaded,
  LogLink,
  Muted,
  PageTitle,
  StateChip,
} from "../components/common";
import { useNotify } from "../components/notify";
import { useQueue } from "../components/useQueue";
import { XesSpectra } from "../components/XesSpectra";
import { fixed, fmtTime } from "../format";
import { useWho } from "../who";
import { DatasetForm } from "./config/ConfigDatasets";

type Dataset = Schemas["DatasetOut"];

type Product = Schemas["ProductRow"];
type MergingRow = Schemas["MergingRow"];

const pct = (v: number | null) => fixed(v, 1);

/** One row of the merging statistics table (a resolution bin, or overall). */
function MergingCells({ r }: { r: MergingRow }) {
  return (
    <>
      <TableCell align="right">
        {fixed(r.d_max, 2)} – {fixed(r.d_min, 2)}
      </TableCell>
      <TableCell align="right">{r.n_obs ?? ""}</TableCell>
      <TableCell align="right">{r.n_uniq ?? ""}</TableCell>
      <TableCell align="right">{fixed(r.multiplicity, 1)}</TableCell>
      <TableCell align="right">{pct(r.completeness)}</TableCell>
      <TableCell align="right">{fixed(r.i_over_sigma_mean, 2)}</TableCell>
      <TableCell align="right">{fixed(r.r_pim, 3)}</TableCell>
      <TableCell align="right">{fixed(r.r_split, 3)}</TableCell>
      <TableCell align="right">{fixed(r.cc_one_half, 3)}</TableCell>
      <TableCell align="right">{fixed(r.cc_anom, 3)}</TableCell>
    </>
  );
}

/** The merging statistics by resolution bin, from dials.merge.json. */
function MergingTable({ jobId, label }: { jobId: number; label: string }) {
  const table = useQuery({
    queryKey: ["merging", jobId, label],
    queryFn: () =>
      call(
        client.GET("/api/jobs/{job_id}/products/{label}/merging", {
          params: { path: { job_id: jobId, label } },
        }),
      ),
    staleTime: Infinity,
  });
  return (
    <Loaded query={table}>
      {(t) => (
        <Box sx={{ overflowX: "auto" }}>
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell align="right">Resolution (Å)</TableCell>
                <TableCell align="right">N obs</TableCell>
                <TableCell align="right">N uniq</TableCell>
                <TableCell align="right">Multiplicity</TableCell>
                <TableCell align="right">Completeness</TableCell>
                <TableCell align="right">I/σ</TableCell>
                <TableCell align="right">Rpim</TableCell>
                <TableCell align="right">Rsplit</TableCell>
                <TableCell align="right">CC½</TableCell>
                <TableCell align="right">CCanom</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {t.bins.map((r, i) => (
                <TableRow key={i}>
                  <MergingCells r={r} />
                </TableRow>
              ))}
              <TableRow sx={{ "& td": { fontWeight: "bold" } }}>
                <MergingCells r={t.overall} />
              </TableRow>
            </TableBody>
          </Table>
        </Box>
      )}
    </Loaded>
  );
}

/** Links to a product's MTZs (downloads) and merge reports (new tabs). */
function ProductFiles({ jobId, p }: { jobId: number; p: Product }) {
  const href = (name: string) =>
    `/api/jobs/${jobId}/products/${encodeURIComponent(p.label)}/files/${name}`;
  const links: [Schemas["ProductRow"]["files"][number], string, boolean][] = [
    ["merged.mtz", "MTZ", true],
    ["merged_full.mtz", "full MTZ", true],
    ["dials.merge.html", "report", false],
    ["dials.merge_full.html", "full report", false],
  ];
  return (
    <Box sx={{ display: "flex", gap: 1.5, flexWrap: "wrap" }}>
      {links
        .filter(([name]) => p.files.includes(name))
        .map(([name, text, download]) => (
          <MuiLink
            key={name}
            href={href(name)}
            title={name}
            {...(download ? { download: true } : { target: "_blank", rel: "noreferrer" })}
          >
            {text}
          </MuiLink>
        ))}
    </Box>
  );
}

const PRODUCT_COLUMNS = 10;

function ProductRows({ jobId, p }: { jobId: number; p: Product }) {
  const [open, setOpen] = useState(false);
  const st = p.stats;
  const ds = p.downstream;
  const dstats = ds.latest_job?.stats ?? {};
  return (
    <>
      <TableRow sx={{ "& > td": { borderBottom: open ? "unset" : undefined } }}>
        <TableCell padding="checkbox">
          <IconButton
            size="small"
            aria-label={open ? "Hide merging statistics" : "Show merging statistics"}
            onClick={() => setOpen(!open)}
          >
            {open ? <ExpandLessIcon fontSize="small" /> : <ExpandMoreIcon fontSize="small" />}
          </IconButton>
        </TableCell>
        <TableCell>{p.label}</TableCell>
        <TableCell align="right">{fixed(st.d_max, 2)}</TableCell>
        <TableCell align="right">{fixed(st.completeness, 1)}</TableCell>
        <TableCell align="right">{fixed(st.multiplicity, 1)}</TableCell>
        <TableCell align="right">{fixed(st.cc_one_half, 3)}</TableCell>
        <TableCell>
          <ProductFiles jobId={jobId} p={p} />
        </TableCell>
        <TableCell>
          <StateChip state={ds.status} /> <Muted>{ds.detail}</Muted>
          {ds.latest_job && (
            <>
              {" "}
              <LogLink jobId={ds.latest_job.id} />
            </>
          )}
        </TableCell>
        <TableCell align="right">{String(dstats.r_work ?? "")}</TableCell>
        <TableCell align="right">{String(dstats.r_free ?? "")}</TableCell>
      </TableRow>
      <TableRow>
        <TableCell colSpan={PRODUCT_COLUMNS} sx={{ py: 0, ...(open ? {} : { border: 0 }) }}>
          <Collapse in={open} unmountOnExit>
            <Box sx={{ py: 1 }}>
              <MergingTable jobId={jobId} label={p.label} />
            </Box>
          </Collapse>
        </TableCell>
      </TableRow>
    </>
  );
}

function Products({ d, jobId }: { d: Dataset; jobId: number }) {
  return (
    <Box sx={{ overflowX: "auto" }}>
      <Table>
        <TableHead>
          <TableRow>
            <TableCell padding="checkbox" />
            <TableCell>Product</TableCell>
            <TableCell align="right">d_max</TableCell>
            <TableCell align="right">Completeness</TableCell>
            <TableCell align="right">Multiplicity</TableCell>
            <TableCell align="right">CC½</TableCell>
            <TableCell>Files</TableCell>
            <TableCell>Downstream</TableCell>
            <TableCell align="right">R-work</TableCell>
            <TableCell align="right">R-free</TableCell>
          </TableRow>
        </TableHead>
        <TableBody>
          {d.products.map((p) => (
            <ProductRows key={p.label} jobId={jobId} p={p} />
          ))}
        </TableBody>
      </Table>
    </Box>
  );
}

/** The reduce target's status, said plainly: "unresolvable" is mostly
 * runs still being integrated, which is waiting, not an error. */
function ReduceChip({ d }: { d: Dataset }) {
  const { status } = d.reduce;
  if (status !== "unresolvable") {
    return <StateChip state={status} label={`reduce: ${status}`} />;
  }
  return d.members.length && !d.complete ? (
    <StateChip state="" label="reduce: waiting" />
  ) : (
    <StateChip state="unresolvable" label="reduce: can't run" />
  );
}

function AddDataset() {
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  const page = useQuery({
    queryKey: ["config", "datasets"],
    queryFn: () => call(client.GET("/api/config/datasets")),
    enabled: anchor !== null,
  });
  return (
    <>
      <Button variant="contained" onClick={(e) => setAnchor(e.currentTarget)}>
        Add
      </Button>
      <Popover
        open={anchor !== null}
        anchorEl={anchor}
        onClose={() => setAnchor(null)}
        anchorOrigin={{ vertical: "bottom", horizontal: "right" }}
        transformOrigin={{ vertical: "top", horizontal: "right" }}
      >
        <Box sx={{ p: 2, width: "min(720px, calc(100vw - 32px))" }}>
          <Typography variant="h2" sx={{ mb: 1 }}>
            Add a dataset
          </Typography>
          <Loaded query={page}>
            {(p) => <DatasetForm page={p} onSaved={() => setAnchor(null)} />}
          </Loaded>
        </Box>
      </Popover>
    </>
  );
}

/** The dataset's summed XES: its state, what it waits for, and the spectra
 * of the newest finished xes_reduce job. */
function XesSection({ d, onReduce }: { d: Dataset; onReduce: () => void }) {
  const { queue, error, dialog } = useQueue();
  const x = d.xes;
  if (!x) return null;
  const missing = Object.entries(x.missing);
  const { status } = x.state;
  const target = `dataset:${d.name}`;
  const withSpectra = x.members.length - missing.length;
  return (
    <Box sx={{ mt: 2 }}>
      <ErrorAlert error={error} />
      <Box sx={{ display: "flex", gap: 1, alignItems: "center", flexWrap: "wrap" }}>
        <Typography variant="h3">XES</Typography>
        {status === "unresolvable" && x.members.length && !x.complete ? (
          <StateChip state="" label="xes reduce: waiting" />
        ) : (
          <StateChip state={status} label={`xes reduce: ${status}`} />
        )}
        <Muted>
          {x.members.length} runs with Jungfrau data
          {missing.length > 0 && ` · ${missing.length} without current spectra`}
          {status !== "unresolvable" && x.state.detail && ` · ${x.state.detail}`}
          {status === "unresolvable" && x.complete && ` · ${x.state.detail}`}
        </Muted>
        <Box sx={{ flexGrow: 1 }} />
        {x.complete
          ? status !== "unresolvable" && (
              <Button
                variant="outlined"
                onClick={() =>
                  queue({
                    kind: "resubmit",
                    stage: "xes_reduce",
                    targets: [target],
                    force: status === "current",
                  })
                }
              >
                {status === "current" ? "Rerun XES reduce" : "XES reduce now"}
              </Button>
            )
          : withSpectra > 0 && (
              <Tooltip title="Sum the runs with spectra so far. The whole dataset is still reduced once every run has them.">
                <Button variant="outlined" onClick={onReduce}>
                  XES reduce now ({withSpectra} of {x.members.length} runs)
                </Button>
              </Tooltip>
            )}
      </Box>
      {missing.length > 0 && (
        <details>
          <summary>Runs without current spectra</summary>
          <Box component="ul" sx={{ mt: 0.5 }}>
            {missing.map(([run, why]) => (
              <li key={run}>
                <Link to={`/runs/${run}`}>{run}</Link>: {why}
              </li>
            ))}
          </Box>
        </details>
      )}
      {x.latest_done && (
        <Box sx={{ mt: 1 }}>
          <XesSpectra jobId={x.latest_done.id} />
        </Box>
      )}
      {x.jobs.length > 0 && (
        <details style={{ marginTop: 12 }}>
          <summary>Recent XES reduce jobs</summary>
          <Table>
            <TableBody>
              {x.jobs.map((j) => {
                const runs = j.inputs.xes_jobs;
                return (
                  <TableRow key={j.id}>
                    <TableCell>{j.id}</TableCell>
                    <TableCell>
                      <StateChip state={j.state} />
                    </TableCell>
                    <TableCell>{j.approach}</TableCell>
                    <TableCell>
                      {Array.isArray(runs) ? `${runs.length} runs` : ""}
                      {typeof j.inputs.partial_of === "number" &&
                        ` (early, of ${j.inputs.partial_of})`}
                    </TableCell>
                    <TableCell>{fmtTime(j.created_at)}</TableCell>
                    <TableCell>
                      <Muted>{j.message ?? ""}</Muted>
                    </TableCell>
                    <TableCell>
                      <LogLink jobId={j.id} />
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </details>
      )}
      {dialog}
    </Box>
  );
}

function DatasetCard({
  d,
  onReduce,
}: {
  d: Dataset;
  onReduce: (stage: "reduce" | "xes_reduce") => void;
}) {
  const { queue, dialog } = useQueue();
  const missing = Object.entries(d.missing);
  const integrated = d.members.length - missing.length;
  const partialOf = d.latest_done?.inputs.partial_of;
  return (
    <Paper variant="outlined" sx={{ p: 2, mb: 2 }}>
      <Box sx={{ display: "flex", gap: 1, alignItems: "center", flexWrap: "wrap" }}>
        <Typography variant="h2">{d.name}</Typography>
        {d.complete ? (
          <StateChip state="complete" />
        ) : d.members.length ? (
          <StateChip state="incomplete" />
        ) : (
          <StateChip state="" label="no runs" />
        )}
        <ReduceChip d={d} />
        <Muted>{d.reduce.detail}</Muted>
        <Box sx={{ flexGrow: 1 }} />
        {d.complete ? (
          d.reduce.status === "current" ? (
            <Button
              variant="outlined"
              onClick={() =>
                queue({
                  kind: "resubmit",
                  stage: "reduce",
                  targets: [`dataset:${d.name}`],
                  force: true,
                })
              }
            >
              Rerun reduce
            </Button>
          ) : (
            <Button variant="outlined" onClick={() => onReduce("reduce")}>
              Reduce now
            </Button>
          )
        ) : (
          integrated > 0 && (
            <Tooltip title="Reduce the runs integrated so far. The whole dataset is still reduced once every run is.">
              <Button variant="outlined" onClick={() => onReduce("reduce")}>
                Reduce now ({integrated} of {d.members.length} runs)
              </Button>
            </Tooltip>
          )
        )}
      </Box>
      <Typography color="text.secondary" sx={{ my: 1 }}>
        Rule:{" "}
        {Object.entries(d.rule)
          .map(([k, v]) => `${k} ${Array.isArray(v) ? v.join(", ") : v}`)
          .join(" · ")}{" "}
        · {d.members.length} runs
        {missing.length > 0 && ` · ${missing.length} not complete`}
      </Typography>
      {missing.length > 0 && (
        <details>
          <summary>Incomplete runs</summary>
          <Box component="ul" sx={{ mt: 0.5 }}>
            {missing.map(([run, why]) => (
              <li key={run}>
                <Link to={`/runs/${run}`}>{run}</Link>: {why}
              </li>
            ))}
          </Box>
        </details>
      )}
      {d.latest_done && d.products.length > 0 && (
        <>
          <Typography variant="h3" sx={{ mt: 2, mb: 1 }}>
            Products of job {d.latest_done.id}{" "}
            <Muted>
              ({d.latest_done.approach}, {fmtTime(d.latest_done.finished_at)}
              {typeof partialOf === "number" &&
                `, early: ${(d.latest_done.inputs.integrate_jobs as unknown[]).length} of ${partialOf} runs`}
              )
            </Muted>
          </Typography>
          <Products d={d} jobId={d.latest_done.id} />
        </>
      )}
      {d.reduce_jobs.length > 0 && (
        <details style={{ marginTop: 12 }}>
          <summary>Recent reduce jobs</summary>
          <Table>
            <TableBody>
              {d.reduce_jobs.map((j) => {
                const runs = j.inputs.integrate_jobs;
                return (
                  <TableRow key={j.id}>
                    <TableCell>{j.id}</TableCell>
                    <TableCell>
                      <StateChip state={j.state} />
                    </TableCell>
                    <TableCell>{j.approach}</TableCell>
                    <TableCell>
                      {Array.isArray(runs) ? `${runs.length} runs` : ""}
                      {typeof j.inputs.partial_of === "number" &&
                        ` (early, of ${j.inputs.partial_of})`}
                    </TableCell>
                    <TableCell>{fmtTime(j.created_at)}</TableCell>
                    <TableCell>
                      <Muted>{j.message ?? ""}</Muted>
                    </TableCell>
                    <TableCell>
                      <LogLink jobId={j.id} />
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </details>
      )}
      <XesSection d={d} onReduce={() => onReduce("xes_reduce")} />
      {dialog}
    </Paper>
  );
}

export default function Datasets() {
  const datasets = useQuery({
    queryKey: ["datasets"],
    queryFn: () => call(client.GET("/api/datasets")),
  });
  const { who } = useWho();
  const notify = useNotify();
  const queryClient = useQueryClient();
  const reduce = useMutation({
    mutationFn: ({ name, stage }: { name: string; stage: "reduce" | "xes_reduce" }) =>
      call(
        client.POST("/api/datasets/{name}/reduce", {
          params: { path: { name } },
          body: { who, stage },
        }),
      ),
    onSuccess: (r) => {
      notify(
        Object.entries(r.outcome)
          .map(([t, o]) => `${t}: ${o}`)
          .join("; ") || "Nothing to do",
      );
      queryClient.invalidateQueries();
    },
  });
  return (
    <>
      <Box sx={{ display: "flex", gap: 2, alignItems: "flex-start" }}>
        <Box sx={{ flexGrow: 1 }}>
          <PageTitle sub="A dataset is reduced automatically once every confirmed run it contains has a current integrate result. Datasets are defined in the config.">
            Datasets
          </PageTitle>
        </Box>
        <AddDataset />
      </Box>
      <ErrorAlert error={reduce.error} />
      <Loaded query={datasets}>
        {(list) =>
          list.length ? (
            list.map((d) => (
              <DatasetCard
                key={d.name}
                d={d}
                onReduce={(stage) => reduce.mutate({ name: d.name, stage })}
              />
            ))
          ) : (
            <Typography color="text.secondary">
              No datasets defined yet: use Add, or <Link to="/config/datasets">the config</Link>.
            </Typography>
          )
        }
      </Loaded>
    </>
  );
}
