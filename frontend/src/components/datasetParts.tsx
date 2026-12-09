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
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { apiUrl, call, client, type Schemas } from "../api/client";
import { useSampleDisplays } from "../api/samples";
import {
  CancelJobButton,
  ErrorAlert,
  JobIdLink,
  JobText,
  Link,
  Loaded,
  LogLink,
  Muted,
  StateChip,
} from "./common";
import { DatasetRunsButton } from "./DatasetRunsButton";
import { DimplePreview } from "./DimplePreview";
import { dimpleProduct } from "../pages/datasetInfo";
import { useQueue } from "./useQueue";
import { XesSpectra } from "./XesSpectra";
import { fixed, fmtTime } from "../format";
import { DatasetForm } from "../pages/config/ConfigDatasets";

/** A dataset rule field for the subtitle: lists joined, maps (approaches by stage) as "key: value". */
function ruleValue(v: unknown): string {
  if (v == null) return "";
  if (Array.isArray(v)) return v.map(ruleValue).join(", ");
  if (typeof v === "object")
    return Object.entries(v)
      .filter(([, x]) => ruleValue(x) !== "")
      .map(([k, x]) => `${k}: ${ruleValue(x)}`)
      .join(", ");
  return String(v);
}

export type Dataset = Schemas["DatasetOut"];

type Product = Schemas["ProductRow"];
type MergingRow = Schemas["MergingRow"];

type MergingSummary = NonNullable<Product["merging"]>;

/** Table 1 rows: label, and the value's text from one column. */
const MERGING_ROWS: [string, (r: MergingRow) => string][] = [
  ["High resolution limit (Å)", (r) => fixed(r.d_min, 2)],
  ["Low resolution limit (Å)", (r) => fixed(r.d_max, 2)],
  ["Completeness (%)", (r) => fixed(r.completeness, 1)],
  ["Multiplicity", (r) => fixed(r.multiplicity, 1)],
  ["I/σ", (r) => fixed(r.i_over_sigma_mean, 1)],
  ["Rmerge", (r) => fixed(r.r_merge, 3)],
  ["Rmeas", (r) => fixed(r.r_meas, 3)],
  ["Rpim", (r) => fixed(r.r_pim, 3)],
  ["Rsplit", (r) => fixed(r.r_split, 3)],
  ["CC½", (r) => fixed(r.cc_one_half, 3)],
  ["CCanom", (r) => fixed(r.cc_anom, 3)],
  ["Observations", (r) => (r.n_obs ?? "").toString()],
  ["Unique reflections", (r) => (r.n_uniq ?? "").toString()],
];

/** dials.merge's statistics as its Table 1: overall, low and high bins. */
export function MergingTable({ m }: { m: MergingSummary }) {
  const columns: [string, MergingRow][] = [
    ["Overall", m.overall],
    ["Low", m.low],
    ["High", m.high],
  ];
  return (
    <Table size="small" sx={{ width: "auto" }}>
      <TableHead>
        <TableRow>
          <TableCell />
          {columns.map(([name]) => (
            <TableCell key={name} align="right">
              {name}
            </TableCell>
          ))}
        </TableRow>
      </TableHead>
      <TableBody>
        {MERGING_ROWS.map(([label, value]) => (
          <TableRow key={label}>
            <TableCell component="th" scope="row">
              {label}
            </TableCell>
            {columns.map(([name, r]) => (
              <TableCell key={name} align="right">
                {value(r)}
              </TableCell>
            ))}
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

/** Links to a product's MTZs (downloads) and merge reports (new tabs). */
export function ProductFiles({ jobId, p }: { jobId: number; p: Product }) {
  const href = (name: string) =>
    apiUrl(`/api/jobs/${jobId}/products/${encodeURIComponent(p.label)}/files/${name}`);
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

function ProductRows({
  jobId,
  p,
  early = "",
}: {
  jobId: number;
  p: Product;
  /** The reduce was early: the runs it covered, e.g. " (128 of 129 runs)" */
  early?: string;
}) {
  const [open, setOpen] = useState(false);
  const st = p.stats;
  const ds = p.downstream;
  const dstats = ds.latest_job?.stats ?? {};
  return (
    <>
      <TableRow sx={{ "& > td": { borderBottom: open ? "unset" : undefined } }}>
        <TableCell padding="checkbox">
          {p.merging && (
            <IconButton
              size="small"
              aria-label={open ? "Hide merging statistics" : "Show merging statistics"}
              onClick={() => setOpen(!open)}
            >
              {open ? <ExpandLessIcon fontSize="small" /> : <ExpandMoreIcon fontSize="small" />}
            </IconButton>
          )}
        </TableCell>
        <TableCell>
          {p.label}
          {early}
        </TableCell>
        <TableCell align="right">{fixed(st.d_min, 2)}</TableCell>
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
          <Collapse in={open && !!p.merging} unmountOnExit>
            <Box sx={{ py: 1 }}>{p.merging && <MergingTable m={p.merging} />}</Box>
          </Collapse>
        </TableCell>
      </TableRow>
    </>
  );
}

export function Products({ d, jobId }: { d: Dataset; jobId: number }) {
  // The products are of `d.latest_done`; if it was an early reduce, say so on
  // each: "all (128 of 129 runs)".
  const runs = d.latest_done?.inputs.integrate_jobs;
  const partialOf = d.latest_done?.inputs.partial_of;
  const early =
    typeof partialOf === "number" && Array.isArray(runs)
      ? ` (${runs.length} of ${partialOf} runs)`
      : "";
  return (
    <Box sx={{ overflowX: "auto" }}>
      <Table>
        <TableHead>
          <TableRow>
            <TableCell padding="checkbox" />
            <TableCell>Product</TableCell>
            <TableCell align="right">d_min</TableCell>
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
            <ProductRows key={p.label} jobId={jobId} p={p} early={early} />
          ))}
        </TableBody>
      </Table>
    </Box>
  );
}

/** Member runs whose result is stale, which the dataset waits for: the
 * scheduler runs a stage once by itself, so a person queues these. */
export function StaleWaiting({
  stage,
  targets,
}: {
  stage: "integrate" | "xes";
  targets: string[];
}) {
  const { queue, error } = useQueue();
  if (!targets.length) return null;
  const n = targets.length;
  const what =
    stage === "integrate" ? `integration${n === 1 ? "" : "s"}` : `XES result${n === 1 ? "" : "s"}`;
  return (
    <>
      <StateChip
        state="stale"
        label={`waiting for ${n} stale ${what}`}
        title={`Not run by themselves: reprocess them here or on the Stale page.\n${targets.join(", ")}`}
      />
      <Button variant="outlined" onClick={() => queue({ kind: "reprocess", stage, targets })}>
        Reprocess {n} stale {what}
      </Button>
      <ErrorAlert error={error} />
    </>
  );
}

/** Member runs whose job with the current inputs failed: nothing reruns
 * those by itself either, so a person retries them. */
export function FailedWaiting({
  stage,
  targets,
}: {
  stage: "integrate" | "xes";
  targets: string[];
}) {
  const { queue, error } = useQueue();
  if (!targets.length) return null;
  const n = targets.length;
  const what =
    stage === "integrate" ? `integration${n === 1 ? "" : "s"}` : `XES result${n === 1 ? "" : "s"}`;
  return (
    <>
      <StateChip
        state="failed"
        label={`${n} failed ${what}`}
        title={`Not rerun by themselves: retry them here.\n${targets.join(", ")}`}
      />
      <Button variant="outlined" onClick={() => queue({ kind: "resubmit", stage, targets })}>
        Retry {n} failed {what}
      </Button>
      <ErrorAlert error={error} />
    </>
  );
}

/** The reduce target's status, said plainly: "unresolvable" is mostly
 * runs still being integrated, which is waiting, not an error. */
export function ReduceChip({ d }: { d: Dataset }) {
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

export function AddDataset() {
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
export function XesSection({ d, onReduce }: { d: Dataset; onReduce: () => void }) {
  const { queue, error } = useQueue();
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
          <DatasetRunsButton
            name={d.name}
            count={x.members.length}
            xes
            label={`${x.members.length} runs with Jungfrau data`}
          />
          {missing.length > 0 && ` · ${missing.length} without current spectra`}
          {status !== "unresolvable" && x.state.detail && ` · ${x.state.detail}`}
          {status === "unresolvable" && x.complete && ` · ${x.state.detail}`}
        </Muted>
        <StaleWaiting stage="xes" targets={x.stale} />
        <FailedWaiting stage="xes" targets={x.failed} />
        <Box sx={{ flexGrow: 1 }} />
        {x.reduce_running != null
          ? null
          : x.complete
            ? // A current result needs nothing (a new xes version makes it stale)
              status !== "unresolvable" &&
              status !== "current" && (
                <Button
                  variant="outlined"
                  onClick={() =>
                    queue({ kind: "resubmit", stage: "xes_reduce", targets: [target] })
                  }
                >
                  XES reduce now
                </Button>
              )
            : withSpectra > 0 && (
                <Tooltip
                  title={
                    x.reduce_now_blocked ? (
                      <JobText text={`Nothing to do: ${x.reduce_now_blocked}`} />
                    ) : (
                      "Sum the runs with spectra so far, replacing an active XES reduce over fewer. The whole dataset is still reduced once every run has them."
                    )
                  }
                >
                  {/* A span, so a disabled button still shows why */}
                  <span>
                    <Button variant="outlined" disabled={!!x.reduce_now_blocked} onClick={onReduce}>
                      XES reduce now ({withSpectra} of {x.members.length} runs)
                    </Button>
                  </span>
                </Tooltip>
              )}
      </Box>
      {missing.length > 0 && (
        <details>
          <summary>Runs without current spectra</summary>
          <Box component="ul" sx={{ mt: 0.5 }}>
            {missing.map(([run, why]) => (
              <li key={run}>
                <Link to={`/runs/${run}`}>{run}</Link>: <JobText text={why} />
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
                    <TableCell>
                      <JobIdLink jobId={j.id} />
                    </TableCell>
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
                      <CancelJobButton jobId={j.id} state={j.state} />
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </details>
      )}
    </Box>
  );
}

/** Everything about one dataset: the dataset page's content. */
export function DatasetCard({
  d,
  onReduce,
  onPage = false,
}: {
  d: Dataset;
  onReduce: (stage: "reduce" | "xes_reduce") => void;
  /** On the dataset's own page: its title is the page's */
  onPage?: boolean;
}) {
  const { queue } = useQueue();
  const { sampleLabel } = useSampleDisplays();
  const missing = Object.entries(d.missing);
  const integrated = d.members.length - missing.length;
  const partialOf = d.latest_done?.inputs.partial_of;
  const dimple = dimpleProduct(d);
  // An XES-only dataset has no Rayonix reduce (config.DatasetRule.kind)
  const diffraction = d.rule.kind !== "xes";
  return (
    <Paper
      variant="outlined"
      sx={{ p: 2, mb: 2, display: "flex", gap: 2, alignItems: "flex-start" }}
    >
      <Box sx={{ flexGrow: 1, minWidth: 0 }}>
        <Box sx={{ display: "flex", gap: 1, alignItems: "center", flexWrap: "wrap" }}>
          {!onPage && <Typography variant="h2">{d.name}</Typography>}
          {!diffraction && <StateChip state="" label="XES only" />}
          {diffraction && d.rule.kind === "diffraction" && (
            <StateChip state="" label="diffraction only" />
          )}
          {diffraction && (
            <>
              {d.complete ? (
                <StateChip state="complete" />
              ) : d.members.length ? (
                <StateChip state="incomplete" />
              ) : (
                <StateChip state="" label="no runs" />
              )}
              <ReduceChip d={d} />
              <Muted>{d.reduce.detail}</Muted>
              <StaleWaiting stage="integrate" targets={d.stale} />
              <FailedWaiting stage="integrate" targets={d.failed} />
              <Box sx={{ flexGrow: 1 }} />
              {d.complete && d.reduce.status === "current" && (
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
              )}
              {d.complete && d.reduce.status !== "current" && d.reduce.status !== "running" && (
                <Button variant="outlined" onClick={() => onReduce("reduce")}>
                  Reduce now
                </Button>
              )}
              {!d.complete && integrated > 0 && (
                <Tooltip title="Reduce the runs integrated so far. The whole dataset is still reduced once every run is.">
                  <Button variant="outlined" onClick={() => onReduce("reduce")}>
                    Reduce now ({integrated} of {d.members.length} runs)
                  </Button>
                </Tooltip>
              )}
            </>
          )}
        </Box>
        <Typography color="text.secondary" sx={{ my: 1 }}>
          Rule:{" "}
          {Object.entries(d.rule)
            .filter(([k, v]) => k !== "kind" && k !== "note" && ruleValue(v) !== "")
            .map(
              ([k, v]) =>
                `${k} ${k === "sample" && typeof v === "string" ? sampleLabel(v) : ruleValue(v)}`,
            )
            .join(" · ")}{" "}
          · <DatasetRunsButton name={d.name} count={d.members.length} />
          {diffraction && missing.length > 0 && ` · ${missing.length} not complete`}
        </Typography>
        {diffraction && missing.length > 0 && (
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
        {diffraction && d.latest_done && d.products.length > 0 && (
          <>
            <Typography variant="h3" sx={{ mt: 2, mb: 1 }}>
              Products of job <JobIdLink jobId={d.latest_done.id} />{" "}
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
        {diffraction && d.reduce_jobs.length > 0 && (
          <details style={{ marginTop: 12 }}>
            <summary>Recent reduce jobs</summary>
            <Table>
              <TableBody>
                {d.reduce_jobs.map((j) => {
                  const runs = j.inputs.integrate_jobs;
                  return (
                    <TableRow key={j.id}>
                      <TableCell>
                        <JobIdLink jobId={j.id} />
                      </TableCell>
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
                        <CancelJobButton jobId={j.id} state={j.state} />
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </details>
        )}
        <XesSection d={d} onReduce={() => onReduce("xes_reduce")} />
      </Box>
      {dimple && (
        <DimplePreview
          key={dimple.jobId}
          jobId={dimple.jobId}
          title={dimple.label === "all" ? d.name : `${d.name} ${dimple.label}`}
        />
      )}
    </Paper>
  );
}
