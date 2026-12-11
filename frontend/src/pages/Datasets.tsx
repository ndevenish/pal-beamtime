import MoreHorizIcon from "@mui/icons-material/MoreHoriz";
import StarIcon from "@mui/icons-material/Star";
import StarBorderIcon from "@mui/icons-material/StarBorder";
import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import ButtonBase from "@mui/material/ButtonBase";
import Checkbox from "@mui/material/Checkbox";
import FormControlLabel from "@mui/material/FormControlLabel";
import IconButton from "@mui/material/IconButton";
import Menu from "@mui/material/Menu";
import MenuItem from "@mui/material/MenuItem";
import Paper from "@mui/material/Paper";
import Popover from "@mui/material/Popover";
import ToggleButton from "@mui/material/ToggleButton";
import ToggleButtonGroup from "@mui/material/ToggleButtonGroup";
import TextField from "@mui/material/TextField";
import Tooltip from "@mui/material/Tooltip";
import Typography from "@mui/material/Typography";
import { blue } from "@mui/material/colors";
import { useQuery } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { useLocation, useSearchParams } from "react-router";
import { call, client, type Schemas } from "../api/client";
import { useCanEdit } from "../api/queries";
import { useSampleDisplays, type SampleLabel } from "../api/samples";
import {
  ErrorAlert,
  JobText,
  Link,
  Loaded,
  Muted,
  PageTitle,
  StateChip,
} from "../components/common";
import {
  AddDataset,
  MergingTable,
  ProductFiles,
  ReduceChip,
  type Dataset,
} from "../components/datasetParts";
import { DatasetRunsButton } from "../components/DatasetRunsButton";
import { DIMPLE_PREVIEW_SIZE as PREVIEW, DimplePreview } from "../components/DimplePreview";
import { useQueue } from "../components/useQueue";
import { XesSpectraCompact } from "../components/XesSpectra";
import { useDatasetFavorites } from "../datasetFavorites";
import { fixed } from "../format";
import { useWho } from "../who";
import { datasetKind, datasetPath, dimpleProduct, lastActivity, useReduceNow } from "./datasetInfo";

type Product = Schemas["ProductRow"];
type Stage = "reduce" | "xes_reduce";

// Card padding, above and below
const PAD = 16;
const PRIMARY_STRIPE_WIDTH = 24;
// Things in a card that are clickable themselves sit above the link that
// covers the rest of it
const above = { position: "relative", zIndex: 1 } as const;
const SORT_KEY = "pal.datasets.sort";
const SORTS = ["config", "activity", "images"] as const;
type Sort = (typeof SORTS)[number];

function storedSort(): Sort {
  try {
    const v = localStorage.getItem(SORT_KEY) as Sort | null;
    return SORTS.includes(v as Sort) ? (v as Sort) : "config";
  } catch {
    return "config";
  }
}

/** One product's headline numbers; clicking shows its Table 1. */
function ProductStats({ jobId, p, dense = false }: { jobId: number; p: Product; dense?: boolean }) {
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  const st = p.stats;
  const ds = p.downstream.latest_job?.stats ?? {};
  const numbers = [
    st.d_min != null && `${fixed(st.d_min, 2)} Å`,
    st.completeness != null && `${fixed(st.completeness, 1)}%`,
    st.multiplicity != null && `×${fixed(st.multiplicity, 1)}`,
    st.cc_one_half != null && `CC½ ${fixed(st.cc_one_half, 3)}`,
  ].filter(Boolean);
  const refined =
    ds.r_free != null ? `R-work ${String(ds.r_work ?? "—")} · R-free ${String(ds.r_free)}` : null;
  return (
    <Box sx={above}>
      <ButtonBase
        onClick={(e) => setAnchor(e.currentTarget)}
        disabled={!p.merging}
        title={p.merging ? "Show the merging statistics" : undefined}
        sx={{
          display: "block",
          textAlign: "left",
          borderRadius: 1,
          px: 0.5,
          "&:hover": { bgcolor: "action.selected" },
        }}
      >
        <Typography variant="body2" component="span" sx={{ fontWeight: 600 }}>
          {p.label}
        </Typography>{" "}
        <Typography variant="body2" component="span">
          {numbers.join(" · ") || "no statistics"}
        </Typography>
        {refined && !dense && (
          <Typography variant="body2" color="text.secondary">
            {refined}
          </Typography>
        )}
      </ButtonBase>
      {!dense && (
        <Box sx={{ px: 0.5, fontSize: 14 }}>
          <ProductFiles jobId={jobId} p={p} />
        </Box>
      )}
      <Popover
        open={anchor !== null}
        anchorEl={anchor}
        onClose={() => setAnchor(null)}
        anchorOrigin={{ vertical: "bottom", horizontal: "left" }}
      >
        <Box sx={{ p: 2 }}>
          <Typography variant="h3" sx={{ mb: 1 }}>
            {p.label}
          </Typography>
          {p.merging && <MergingTable m={p.merging} />}
        </Box>
      </Popover>
    </Box>
  );
}

/** The latest reduce's products, as headline numbers (diffraction only). */
function StatsSummary({ d }: { d: Dataset }) {
  const job = d.latest_done;
  if (!job || !d.products.length)
    return <Muted>No merged data yet{d.reduce.detail ? `: ${d.reduce.detail}` : ""}.</Muted>;
  return (
    <Box sx={{ display: "flex", flexDirection: "column", gap: 1, overflow: "auto" }}>
      {d.products.map((p) => (
        <ProductStats key={p.label} jobId={job.id} p={p} />
      ))}
    </Box>
  );
}

/** The dimple snapshot, or a placeholder of the same size saying why there
 * isn't one. */
function DimpleSlot({ d }: { d: Dataset }) {
  const dimple = dimpleProduct(d);
  if (dimple)
    return (
      <Box sx={{ ...above, flexShrink: 0 }}>
        <DimplePreview
          key={dimple.jobId}
          jobId={dimple.jobId}
          title={dimple.label === "all" ? d.name : `${d.name} ${dimple.label}`}
        />
      </Box>
    );
  const product = d.products.find((p) => p.label === "all") ?? d.products[0];
  const why = product
    ? `dimple: ${product.downstream.status}${product.downstream.detail ? ` (${product.downstream.detail})` : ""}`
    : d.latest_done
      ? "no products"
      : "not reduced yet";
  return (
    <Box
      sx={{
        width: PREVIEW,
        height: PREVIEW,
        flexShrink: 0,
        borderRadius: 1,
        bgcolor: "action.hover",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        textAlign: "center",
        p: 2,
      }}
    >
      <Muted>{why}</Muted>
    </Box>
  );
}

/** The summed XES as small plots, or why there aren't any yet. */
function XesSlot({ d }: { d: Dataset }) {
  const x = d.xes;
  if (x?.latest_done)
    return (
      <Box sx={{ flexGrow: 1, minWidth: 0, pointerEvents: "none" }}>
        <XesSpectraCompact jobId={x.latest_done.id} height={PREVIEW} />
      </Box>
    );
  return (
    <Box
      sx={{
        flexGrow: 1,
        height: PREVIEW,
        borderRadius: 1,
        bgcolor: "action.hover",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        p: 2,
      }}
    >
      <Muted>No XES spectra yet{x?.state.detail ? `: ${x.state.detail}` : ""}</Muted>
    </Box>
  );
}

/** A few pills: runs, each reduce's state, dimple, and anything waiting on a
 * person. */
function Pills({ d }: { d: Dataset }) {
  const kind = datasetKind(d);
  const x = d.xes;
  const pills: ReactNode[] = [];
  if (kind !== "xes") {
    const missing = Object.keys(d.missing).length;
    const n = d.members.length;
    pills.push(
      <DatasetRunsButton
        key="runs"
        name={d.name}
        count={n}
        state={!n ? "" : missing ? "incomplete" : "complete"}
        label={!n ? "no runs" : missing ? `${n - missing} of ${n} runs integrated` : undefined}
      />,
      <ReduceChip key="reduce" d={d} />,
    );
    const product = d.products.find((p) => p.label === "all") ?? d.products[0];
    if (product) {
      const ds = product.downstream;
      const rfree = ds.latest_job?.state === "done" ? ds.latest_job.stats?.r_free : undefined;
      pills.push(
        <StateChip
          key="dimple"
          state={ds.status}
          label={rfree != null ? `dimple: R-free ${String(rfree)}` : `dimple: ${ds.status}`}
          title={ds.detail || undefined}
        />,
      );
    }
  }
  if (x && kind !== "diffraction") {
    const missing = Object.keys(x.missing).length;
    const n = x.members.length;
    if (kind === "xes")
      pills.push(
        <DatasetRunsButton
          key="xruns"
          name={d.name}
          count={n}
          xes
          state={!n ? "" : missing ? "incomplete" : "complete"}
          label={!n ? "no runs" : missing ? `${n - missing} of ${n} runs with spectra` : undefined}
        />,
      );
    const { status, detail } = x.state;
    pills.push(
      status === "unresolvable" && n && !x.complete ? (
        <StateChip key="xes" state="" label="XES reduce: waiting" />
      ) : status === "unresolvable" && n ? (
        <StateChip key="xes" state="unresolvable" label="XES reduce: can't run" title={detail} />
      ) : (
        <StateChip
          key="xes"
          state={status}
          label={`XES reduce: ${status}`}
          title={detail || undefined}
        />
      ),
    );
  }
  const stale =
    (kind !== "xes" ? d.stale.length : 0) + (kind !== "diffraction" ? (x?.stale.length ?? 0) : 0);
  const failed =
    (kind !== "xes" ? d.failed.length : 0) + (kind !== "diffraction" ? (x?.failed.length ?? 0) : 0);
  if (failed)
    pills.push(
      <StateChip
        key="failed"
        state="failed"
        label={`${failed} failed result${failed === 1 ? "" : "s"} to retry`}
      />,
    );
  if (stale)
    pills.push(
      <StateChip
        key="stale"
        state="stale"
        label={`${stale} stale result${stale === 1 ? "" : "s"} to reprocess`}
      />,
    );
  return <Box sx={{ display: "flex", gap: 0.5, flexWrap: "wrap" }}>{pills}</Box>;
}

// `blocked`: why the action would do nothing, shown on a disabled button
type Action = { label: string; run: () => void; tip?: string; needed: boolean; blocked?: string };

/** The card's buttons: what the dataset needs first, the rest in a menu. */
function Actions({ d, onReduce }: { d: Dataset; onReduce: (stage: Stage) => void }) {
  const canEdit = useCanEdit();
  const { queue, error } = useQueue();
  const [menu, setMenu] = useState<HTMLElement | null>(null);
  const kind = datasetKind(d);
  const target = `dataset:${d.name}`;
  const actions: Action[] = [];
  if (kind !== "xes") {
    const n = d.members.length;
    const integrated = n - Object.keys(d.missing).length;
    if (d.complete && d.reduce.status === "current")
      actions.push({
        label: "Rerun reduce",
        needed: false,
        run: () => queue({ kind: "resubmit", stage: "reduce", targets: [target], force: true }),
      });
    else if (d.complete && d.reduce.status !== "running")
      actions.push({ label: "Reduce now", needed: true, run: () => onReduce("reduce") });
    else if (!d.complete && integrated > 0)
      actions.push({
        label: `Reduce now (${integrated} of ${n})`,
        needed: false,
        tip: "Reduce the runs integrated so far. The whole dataset is still reduced once every run is.",
        run: () => onReduce("reduce"),
      });
    if (d.stale.length)
      actions.push({
        label: `Reprocess ${d.stale.length} stale integration${d.stale.length === 1 ? "" : "s"}`,
        needed: true,
        run: () => queue({ kind: "reprocess", stage: "integrate", targets: d.stale }),
      });
    if (d.failed.length)
      actions.push({
        label: `Retry ${d.failed.length} failed integration${d.failed.length === 1 ? "" : "s"}`,
        needed: true,
        run: () => queue({ kind: "resubmit", stage: "integrate", targets: d.failed }),
      });
  }
  const x = d.xes;
  if (x && kind !== "diffraction") {
    const { status } = x.state;
    const n = x.members.length;
    const withSpectra = n - Object.keys(x.missing).length;
    // Nothing to offer while a reduce over these runs is already active
    const idle = x.reduce_running == null;
    // A current result needs nothing (a new xes version makes it stale)
    if (idle && x.complete && status !== "unresolvable" && status !== "current")
      actions.push({
        label: "XES reduce now",
        needed: true,
        run: () => queue({ kind: "resubmit", stage: "xes_reduce", targets: [target] }),
      });
    else if (idle && !x.complete && withSpectra > 0)
      actions.push({
        label: `XES reduce now (${withSpectra} of ${n})`,
        needed: false,
        tip: "Sum the runs with spectra so far, replacing an active XES reduce over fewer. The whole dataset is still reduced once every run has them.",
        blocked: x.reduce_now_blocked ?? undefined,
        run: () => onReduce("xes_reduce"),
      });
    if (x.stale.length)
      actions.push({
        label: `Reprocess ${x.stale.length} stale XES result${x.stale.length === 1 ? "" : "s"}`,
        needed: true,
        run: () => queue({ kind: "reprocess", stage: "xes", targets: x.stale }),
      });
    if (x.failed.length)
      actions.push({
        label: `Retry ${x.failed.length} failed XES result${x.failed.length === 1 ? "" : "s"}`,
        needed: true,
        run: () => queue({ kind: "resubmit", stage: "xes", targets: x.failed }),
      });
  }
  // What the dataset waits for first; reruns last
  actions.sort((a, b) => Number(b.needed) - Number(a.needed));
  const shown = actions.slice(0, 2);
  const rest = actions.slice(2);
  if (!canEdit) return null;
  return (
    <Box sx={{ ...above, display: "flex", gap: 1, flexWrap: "wrap", alignItems: "center" }}>
      {shown.map((a) => {
        const button = (
          <Button
            key={a.label}
            size="small"
            variant={a.needed ? "contained" : "outlined"}
            disabled={!!a.blocked}
            onClick={a.run}
          >
            {a.label}
          </Button>
        );
        const tip = a.blocked ? <JobText text={`Nothing to do: ${a.blocked}`} /> : a.tip;
        return tip ? (
          <Tooltip key={a.label} title={tip}>
            {/* A span, so a disabled button still shows why */}
            <span>{button}</span>
          </Tooltip>
        ) : (
          button
        );
      })}
      {rest.length > 0 && (
        <>
          <IconButton
            size="small"
            aria-label="More actions"
            onClick={(e) => setMenu(e.currentTarget)}
          >
            <MoreHorizIcon fontSize="small" />
          </IconButton>
          <Menu anchorEl={menu} open={menu !== null} onClose={() => setMenu(null)}>
            {rest.map((a) => (
              <MenuItem
                key={a.label}
                disabled={!!a.blocked}
                onClick={() => {
                  setMenu(null);
                  a.run();
                }}
              >
                {a.label}
              </MenuItem>
            ))}
          </Menu>
        </>
      )}
      <ErrorAlert error={error} />
    </Box>
  );
}

/** A card that opens the dataset's page, with optional plots and snapshot. */
function DatasetTile({
  d,
  favorite,
  onToggleFavorite,
  onReduce,
  sampleLabel,
  showPreviews = true,
}: {
  d: Dataset;
  favorite: boolean;
  onToggleFavorite: (() => void) | undefined;
  onReduce: (stage: Stage) => void;
  sampleLabel: SampleLabel;
  showPreviews?: boolean;
}) {
  const { search } = useLocation();
  const primary = d.rule.primary === true;
  const samples = d.samples.map((key) => sampleLabel(key)).join(", ");
  const kind = datasetKind(d);
  const all = d.products.find((p) => p.label === "all") ?? d.products[0];
  return (
    <Paper
      variant="outlined"
      sx={{
        position: "relative",
        p: `${PAD}px`,
        ...(primary && { pl: `${PAD + PRIMARY_STRIPE_WIDTH}px` }),
        display: "grid",
        gridTemplateColumns: "minmax(0, 1fr)",
        ...(showPreviews && {
          mb: 2,
          gridTemplateColumns: { xs: "1fr", lg: "1fr 2fr" },
          gap: 2,
          height: { lg: PREVIEW + 2 * PAD },
        }),
        transition: "background-color 120ms",
        "&:hover": { bgcolor: "action.hover" },
      }}
    >
      {primary && (
        <Box
          sx={{
            position: "absolute",
            inset: "0 auto 0 0",
            width: PRIMARY_STRIPE_WIDTH,
            borderTopLeftRadius: "inherit",
            borderBottomLeftRadius: "inherit",
            bgcolor: blue[800],
            color: "#fff",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
          }}
        >
          <Typography
            variant="caption"
            sx={{ transform: "rotate(90deg)", fontWeight: 700, letterSpacing: "0.08em" }}
          >
            PRIMARY
          </Typography>
        </Box>
      )}
      <Box sx={{ display: "flex", flexDirection: "column", gap: 1, minWidth: 0, minHeight: 0 }}>
        <Box sx={{ display: "flex", alignItems: "center", gap: 0.5 }}>
          <Tooltip title={favorite ? "Remove from favorites" : "Add to favorites"}>
            <IconButton
              size="small"
              aria-label={`Favorite ${d.name}`}
              aria-pressed={favorite}
              aria-disabled={!onToggleFavorite}
              onClick={onToggleFavorite}
              sx={{ ...above, flexShrink: 0, ...(favorite && { color: "warning.main" }) }}
            >
              {favorite ? <StarIcon fontSize="small" /> : <StarBorderIcon fontSize="small" />}
            </IconButton>
          </Tooltip>
          <Typography variant="h2" sx={{ m: 0, overflowWrap: "anywhere" }}>
            <Link
              to={datasetPath(d.name) + search}
              sx={{
                color: "inherit",
                textDecoration: "none",
                // The link covers the whole card
                "&::after": { content: '""', position: "absolute", inset: 0 },
              }}
            >
              {d.name}
            </Link>{" "}
            <Box component="span" sx={{ fontWeight: "normal" }}>
              ({samples && `${samples}, `}
              <DatasetRunsButton name={d.name} count={d.members.length} />)
            </Box>
            {kind !== "both" && (
              <Muted> · {kind === "xes" ? "XES only" : "diffraction only"}</Muted>
            )}
          </Typography>
        </Box>
        <Pills d={d} />
        {kind === "both" && d.latest_done && all && (
          <ProductStats jobId={d.latest_done.id} p={all} dense />
        )}
        {!showPreviews && kind === "diffraction" && <StatsSummary d={d} />}
        <Box sx={{ mt: "auto", display: "flex", flexDirection: "column", gap: 0.5 }}>
          {typeof d.rule.note === "string" && d.rule.note && (
            <Typography
              variant="body2"
              title={d.rule.note}
              sx={{
                whiteSpace: "pre-line",
                overflowWrap: "anywhere",
                ...(showPreviews && {
                  overflow: "hidden",
                  display: "-webkit-box",
                  WebkitLineClamp: 3,
                  WebkitBoxOrient: "vertical",
                }),
                fontStyle: "italic",
              }}
            >
              {d.rule.note}
            </Typography>
          )}
          <Actions d={d} onReduce={onReduce} />
        </Box>
      </Box>
      {showPreviews && (
        <Box
          sx={{
            display: "flex",
            gap: 2,
            minWidth: 0,
            flexWrap: { xs: "wrap", lg: "nowrap" },
            justifyContent: "flex-end",
          }}
        >
          {kind === "diffraction" && (
            <Box sx={{ flexGrow: 1, minWidth: 0, maxHeight: PREVIEW, display: "flex" }}>
              <StatsSummary d={d} />
            </Box>
          )}
          {kind !== "diffraction" && <XesSlot d={d} />}
          {kind !== "xes" && <DimpleSlot d={d} />}
        </Box>
      )}
    </Paper>
  );
}

export default function Datasets() {
  const datasets = useQuery({
    queryKey: ["datasets"],
    queryFn: () => call(client.GET("/api/datasets")),
  });
  const reduce = useReduceNow();
  const { sampleLabel } = useSampleDisplays();
  const [params, setParams] = useSearchParams();
  const requestedSort = params.get("sort") as Sort | null;
  const sort = requestedSort && SORTS.includes(requestedSort) ? requestedSort : storedSort();
  const search = params.get("q") ?? "";
  const primaryOnly = params.get("primary") === "1";
  const setViewParam = (key: string, value: string) => {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value);
    else next.delete(key);
    setParams(next, { replace: true });
  };
  const who = useWho().who.trim();
  const {
    favorites,
    canToggle,
    error: favoritesError,
    toggle: toggleFavorite,
  } = useDatasetFavorites(who);
  const favoriteAction = (name: string) => (canToggle ? () => toggleFavorite(name) : undefined);
  const changeSort = (value: Sort | null) => {
    if (!value) return;
    setViewParam("sort", value);
    try {
      localStorage.setItem(SORT_KEY, value);
    } catch {
      // A remembered order is only a convenience
    }
  };
  return (
    <>
      <Box sx={{ display: "flex", gap: 2, alignItems: "flex-start", flexWrap: "wrap" }}>
        <Box sx={{ flexGrow: 1 }}>
          <PageTitle sub="A dataset is reduced automatically once every confirmed run it contains has a current result. Click a dataset for everything about it. Datasets are defined in the config.">
            Datasets
          </PageTitle>
        </Box>
        <Box sx={{ display: "flex", flexDirection: "column", gap: 1, alignItems: "flex-end" }}>
          <Box sx={{ display: "flex", gap: 2, alignItems: "center", flexWrap: "wrap" }}>
            <ToggleButtonGroup
              size="small"
              exclusive
              value={sort}
              onChange={(_e, v: Sort | null) => changeSort(v)}
              aria-label="Order"
            >
              <ToggleButton value="config">Newest first</ToggleButton>
              <ToggleButton value="activity">Recent activity</ToggleButton>
              <ToggleButton value="images">Most images</ToggleButton>
            </ToggleButtonGroup>
            <FormControlLabel
              sx={{ m: 0 }}
              label="Primary"
              control={
                <Checkbox
                  size="small"
                  checked={primaryOnly}
                  onChange={(e) => setViewParam("primary", e.target.checked ? "1" : "")}
                />
              }
            />
            <AddDataset />
          </Box>
          <TextField
            size="small"
            label="Search datasets"
            placeholder="Name, tags, comment or notes"
            value={search}
            onChange={(event) => setViewParam("q", event.target.value)}
            sx={{ width: 1, maxWidth: 440 }}
          />
        </Box>
      </Box>
      <ErrorAlert error={reduce.error} />
      <ErrorAlert error={favoritesError} title="Could not sync dataset favorites." />
      <Loaded query={datasets}>
        {(list) => {
          // Newest first: the config lists datasets in the order they were added
          const shown =
            sort === "activity"
              ? [...list].sort((a, b) => lastActivity(b) - lastActivity(a))
              : sort === "images"
                ? [...list].sort((a, b) => b.n_images - a.n_images)
                : [...list].reverse();
          const query = search.trim().toLocaleLowerCase();
          const targets = primaryOnly ? shown.filter((d) => d.rule.primary === true) : shown;
          const filtered = query
            ? targets.filter((d) =>
                [d.name, d.rule.tags, d.rule.note]
                  .filter((value): value is string => typeof value === "string")
                  .some((value) => value.toLocaleLowerCase().includes(query)),
              )
            : targets;
          const favoriteDatasets = targets.filter((d) => favorites.has(d.name));
          return (
            <>
              {favoriteDatasets.length > 0 && (
                <Box component="section" aria-labelledby="dataset-favorites-heading" sx={{ mb: 3 }}>
                  <Typography id="dataset-favorites-heading" variant="h2" sx={{ mb: 1 }}>
                    Favorites
                  </Typography>
                  <Box
                    sx={{
                      display: "grid",
                      gridTemplateColumns: "repeat(auto-fill, min(100%, 250px))",
                      gap: 2,
                    }}
                  >
                    {favoriteDatasets.map((d) => (
                      <DatasetTile
                        key={d.name}
                        d={d}
                        favorite
                        onToggleFavorite={favoriteAction(d.name)}
                        sampleLabel={sampleLabel}
                        onReduce={(stage) => reduce.mutate({ name: d.name, stage })}
                        showPreviews={false}
                      />
                    ))}
                  </Box>
                </Box>
              )}
              {filtered.length ? (
                filtered.map((d) => (
                  <DatasetTile
                    key={d.name}
                    d={d}
                    favorite={favorites.has(d.name)}
                    onToggleFavorite={favoriteAction(d.name)}
                    sampleLabel={sampleLabel}
                    onReduce={(stage) => reduce.mutate({ name: d.name, stage })}
                  />
                ))
              ) : shown.length ? (
                <Typography color="text.secondary">
                  {query
                    ? `No ${primaryOnly ? "primary " : ""}datasets match “${search}”.`
                    : "No datasets marked as Primary Target."}
                </Typography>
              ) : (
                <Typography color="text.secondary">
                  No datasets defined yet: use Add, or <Link to="/config/datasets">the config</Link>
                  .
                </Typography>
              )}
            </>
          );
        }}
      </Loaded>
    </>
  );
}
