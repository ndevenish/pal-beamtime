import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import Divider from "@mui/material/Divider";
import FormControlLabel from "@mui/material/FormControlLabel";
import IconButton from "@mui/material/IconButton";
import InputAdornment from "@mui/material/InputAdornment";
import ListSubheader from "@mui/material/ListSubheader";
import Menu from "@mui/material/Menu";
import MenuItem from "@mui/material/MenuItem";
import Paper from "@mui/material/Paper";
import Switch from "@mui/material/Switch";
import TextField from "@mui/material/TextField";
import Tooltip from "@mui/material/Tooltip";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import ArrowDropDownIcon from "@mui/icons-material/ArrowDropDown";
import ChevronRightIcon from "@mui/icons-material/ChevronRight";
import ClearIcon from "@mui/icons-material/Clear";
import ExpandMoreIcon from "@mui/icons-material/ExpandMore";
import SearchIcon from "@mui/icons-material/Search";
import { useMemo, useState, type KeyboardEvent, type ReactNode } from "react";
import { call, client, type Schemas } from "../api/client";
import { useConfigOverview, useRunsLocked } from "../api/queries";
import { useSampleDisplays, type SampleLabel } from "../api/samples";
import { AutoAnnotationBanner } from "../components/AutoAnnotation";
import { RunsLockedAlert } from "../components/RunsLocked";
import {
  DataTable,
  type Checked,
  type Column,
  type Selection,
  type Sort,
} from "../components/DataTable";
import { ErrorAlert, Link, LogLink, Muted, PageTitle, StateChip } from "../components/common";
import { useNotify } from "../components/notify";
import { useQueue } from "../components/useQueue";
import { TagChips, TagsInput } from "../components/TagsInput";
import {
  bare,
  compressRuns,
  fmtTime,
  isRemoval,
  matchesSearch,
  plural,
  runFilter,
} from "../format";
import { useWho } from "../who";
import { counts, distinct, foldKey, foldRuns, groupId, sum } from "./runGroups";

type RunRow = Schemas["RunSummary"];
type Integration = Schemas["Integration"];

/** An integration's state: its job's while one is under way, and stale for
 * an approach the run has no job with (it has some with another). */
function integrationState(i: Integration): string {
  if (i.status === "active") return i.job?.state ?? "queued";
  return i.status === "none" ? "stale" : i.status;
}

/** One state for a run's integrations (an approach per dataset pin):
 * "partially stale" when some are stale and others not. */
function integrateSummary(r: RunRow): { state: string; approaches: string; title: string } | null {
  const items = r.integrations;
  if (!items.length) {
    // Unconfirmed or marked: its newest job, if any
    return r.job ? { state: r.job.state, approaches: r.job.approach, title: "" } : null;
  }
  const states = items.map(integrationState);
  const title = items.map((i, n) => `${i.label ?? i.approach}: ${states[n]}`).join("\n");
  const approaches = items.map((i) => i.label ?? i.approach).join(", ");
  const nStale = states.filter((s) => s === "stale").length;
  if (nStale && nStale < states.length) return { state: "partially stale", approaches, title };
  const distinctStates = distinct(states);
  const state =
    distinctStates.length === 1
      ? distinctStates[0]
      : (distinctStates.find((s) => s !== "done") ?? "done");
  return { state, approaches, title: items.length > 1 ? title : "" };
}

/** A row of the table: one run (perhaps shown inside an unfolded block), or a block. */
type DisplayRow =
  | { kind: "run"; id: number; run: RunRow; member: boolean }
  | { kind: "group"; id: string; runs: RunRow[]; expanded: boolean };

/** One of a run's integrate results: one per approach it is needed with
 * (the current one first), with its state and the stats of its newest
 * finished job, so a new approach's job doesn't hide the old results. A run
 * that needs none (unconfirmed, marked) has its newest job's. */
type IntegrateLine = {
  approach: string;
  state: string;
  stats: Record<string, unknown> | null | undefined;
};

function integrateLines(r: RunRow): IntegrateLine[] {
  if (r.integrations.length) {
    return r.integrations.map((i) => ({
      approach: i.label ?? i.approach,
      state: integrationState(i),
      stats: i.latest_done?.stats,
    }));
  }
  return r.job ? [{ approach: r.job.approach, state: r.job.state, stats: r.job.stats }] : [];
}

const lineStat = (line: IntegrateLine | undefined, key: string): number | null => {
  const value = line?.stats?.[key];
  return typeof value === "number" ? value : null;
};

/** A run's stat from its first integrate result (for sorting and search). */
const stat = (row: RunRow, key: string): number | null => lineStat(integrateLines(row)[0], key);

/** A row's integrate results by approach: a run's own, or for a block, each
 * approach any of its runs has, with its runs' lines. */
function linesByApproach(row: DisplayRow): [string, IntegrateLine[]][] {
  const runs = row.kind === "run" ? [row.run] : row.runs;
  const by = new Map<string, IntegrateLine[]>();
  for (const r of runs) {
    for (const line of integrateLines(r)) {
      by.set(line.approach, [...(by.get(line.approach) ?? []), line]);
    }
  }
  return [...by];
}

/** Stacked lines, one per integrate approach, when there is more than one. */
function Lines({ children }: { children: ReactNode[] }) {
  return (
    <Box component="span" sx={{ display: "inline-flex", flexDirection: "column", gap: 0.25 }}>
      {children}
    </Box>
  );
}

/** Hits over frames from characterise's screen (every frame with quicken,
 * else the subset DIALS indexed), over a block's runs together. */
const hitRate = (row: DisplayRow): number | null => {
  const runs = (row.kind === "run" ? [row.run] : row.runs).filter((r) => r.screen?.hits != null);
  const hits = sum(runs.map((r) => r.screen?.hits));
  const frames = sum(runs.map((r) => r.screen?.frames));
  return hits != null && frames ? hits / frames : null;
};

// A frozen run isn't reprocessed, but its last result still counts, so it
// isn't shown as an error like the other marks; a hidden one is only kept
// off the list, so it isn't an error either
const markState = (mark: string) =>
  mark === "frozen" ? "frozen" : mark === "hidden" ? "hidden" : "bad";
const markTitle = (mark: string) =>
  mark === "frozen"
    ? "frozen: never reprocessed; its last integrate still goes into reduces"
    : mark === "hidden"
      ? "hidden: not processed, and off the list unless shown"
      : "marked: not processed";

type Detector = Schemas["DetectorOut"];

/** A detector's short name in the Files column. */
const detectorLabel = (d: Detector) =>
  d.kind === "rayonix" ? "Rx" : d.kind === "jungfrau" ? "JF" : d.name;

/** The Files column: each detector's short name ("JF Rx"), ×N for several
 * files, in orange while its files aren't all ready, and for a detector
 * that processing needs (role process) with no file yet. */
function DetectorFiles({ runs: allRuns, detectors }: { runs: RunRow[]; detectors: Detector[] }) {
  const runs = allRuns.filter((r) => r.first_seen != null);
  if (!runs.length) return null;
  const shown = detectors
    .map((d) => {
      const files = sum(runs.map((r) => r.detectors[d.name] ?? 0)) ?? 0;
      const ready = sum(runs.map((r) => r.detectors_ready[d.name] ?? 0)) ?? 0;
      const without = runs.filter((r) => !r.detectors[d.name]).length;
      const needed = d.role === "process";
      if (!files && !needed) return null;
      const label = detectorLabel(d);
      const per = runs.length === 1 && files > 1 ? `×${files}` : "";
      const problems = [
        ready < files && `${ready} of ${files} files ready`,
        needed && without && (runs.length === 1 ? "no file yet" : `${without} runs without a file`),
      ].filter(Boolean);
      return { key: d.name, text: `${label}${per}`, problems, title: `${d.name}: ${files} files` };
    })
    .filter((x) => x !== null)
    .sort((a, b) => a.text.localeCompare(b.text));
  return (
    <Box component="span" sx={{ display: "inline-flex", gap: 0.75 }}>
      {shown.map((x) => (
        <Box
          key={x.key}
          component="span"
          title={x.problems.length ? `${x.title}; ${x.problems.join("; ")}` : x.title}
          sx={x.problems.length ? { color: "warning.main", fontWeight: 600 } : undefined}
        >
          {x.text}
        </Box>
      ))}
    </Box>
  );
}

/** Whether a row is a run marked "bad" or "hidden", or a block of them: such
 * rows are kept short, with only BAD_ROW_COLUMNS filled in. Other marks
 * (non-diffracting, frozen) are shown in full. */
const markedBad = (row: DisplayRow) =>
  (row.kind === "run" ? [row.run] : row.runs).every(
    (r) => r.bad && ["bad", "hidden"].includes(r.mark ?? "bad"),
  );
const dataState = (r: RunRow) =>
  r.ready_at ? "ready" : r.first_seen == null ? "awaiting files" : "arriving";

const BAD_ROW_COLUMNS = ["run", "ready_at", "notes"];
// Half height (no vertical padding, a smaller checkbox and chip), greyed
// out and struck through on a grey background, which the mouse doesn't change
const BAD_ROW_SX = {
  bgcolor: "action.hover",
  "& > td": { py: 0, lineHeight: 1.3, color: "text.disabled", textDecoration: "line-through" },
  "& a": { color: "text.disabled", textDecoration: "line-through" },
  "& .MuiCheckbox-root": { p: 0 },
  "& .MuiChip-root": { height: 18, color: "text.disabled", borderColor: "divider" },
  "& .MuiSvgIcon-root": { fontSize: 18 },
  "&.MuiTableRow-hover:hover": { bgcolor: "action.hover" },
};

/** The Runs table's columns; `toggle` folds or unfolds a block. */
function makeColumns(
  toggle: (id: string) => void,
  detectors: Detector[],
  sampleLabel: SampleLabel,
): Column<DisplayRow>[] {
  // Minimum widths only: every column widens to fit its content (tag pills
  // on one line too) rather than truncating it
  // A column whose value is the run's, or for a block its runs' values: one
  // if they share it, else each ("—" for none). A chip's runs can differ.
  const shared = (
    field: string,
    headerName: string,
    width: number,
    value: (r: RunRow) => string | null | undefined,
  ): Column<DisplayRow> => ({
    field,
    headerName,
    minWidth: width,
    value: (row) => {
      if (row.kind === "run") return value(row.run);
      const values = distinct(row.runs.map((r) => value(r) || "—"));
      return values.length === 1 && values[0] === "—" ? null : values.join(", ");
    },
  });
  // A number column, summed over a block
  const summed = (
    field: string,
    headerName: string,
    width: number,
    value: (r: RunRow) => number | null | undefined,
  ): Column<DisplayRow> => ({
    field,
    headerName,
    minWidth: width,
    type: "number",
    value: (row) => (row.kind === "run" ? value(row.run) : sum(row.runs.map(value))),
  });
  // An integrate stat: the first approach's for sorting, and shown one line
  // per approach (summed over a block's runs) when there are several
  const perApproach = (
    field: string,
    headerName: string,
    width: number,
    key: string,
  ): Column<DisplayRow> => ({
    ...summed(field, headerName, width, (r) => stat(r, key)),
    render: (row) => {
      const lines = linesByApproach(row).map(([approach, ls]) => {
        const value = sum(ls.map((l) => lineStat(l, key)));
        return [approach, value == null ? "" : String(value)] as const;
      });
      if (lines.length <= 1) return lines[0]?.[1] ?? "";
      return (
        <Lines>
          {lines.map(([approach, text]) => (
            <span key={approach} title={approach}>
              {text || "—"}
            </span>
          ))}
        </Lines>
      );
    },
  });
  const columns: Column<DisplayRow>[] = [
    {
      field: "run",
      headerName: "Run",
      minWidth: 150,
      type: "number",
      align: "left",
      value: (row) => (row.kind === "run" ? row.run.run : row.runs[0].run),
      render: (row) => {
        if (row.kind === "run") {
          return (
            <Box component="span" sx={{ pl: row.member ? 4 : 0 }}>
              <Link to={`/runs/${row.run.run}`}>{row.run.run}</Link>
            </Box>
          );
        }
        const runs = row.runs.map((r) => r.run);
        return (
          <Box
            component="span"
            onClick={() => toggle(row.id)}
            title={row.expanded ? "Fold" : "Show each run"}
            sx={{ cursor: "pointer", fontWeight: 500, whiteSpace: "nowrap" }}
          >
            {row.expanded ? (
              <ExpandMoreIcon fontSize="small" sx={{ verticalAlign: "middle" }} />
            ) : (
              <ChevronRightIcon fontSize="small" sx={{ verticalAlign: "middle" }} />
            )}
            {compressRuns(runs)} <Muted>({row.runs.length})</Muted>
          </Box>
        );
      },
    },
    {
      field: "ready_at",
      headerName: "Data",
      minWidth: 80,
      // A marked run shows why it isn't processed, in place of ready/arriving
      value: (row) => {
        const r = row.kind === "run" ? row.run : row.runs[0];
        return r.bad ? (r.mark ?? "bad") : dataState(r);
      },
      render: (row) => {
        if (row.kind === "group") {
          const states = counts(
            row.runs.map((r) => (r.bad ? `bad:${r.mark ?? "bad"}` : dataState(r))),
          );
          return (
            <Box component="span" sx={{ display: "inline-flex", gap: 0.5 }}>
              {states.map(([s, n]) => {
                const bad = s.startsWith("bad:");
                const label = bad ? s.slice(4) : s;
                return (
                  <StateChip
                    key={s}
                    state={bad ? markState(label) : s}
                    label={states.length > 1 ? `${n} ${label}` : label}
                    title={bad ? markTitle(label) : undefined}
                  />
                );
              })}
            </Box>
          );
        }
        const r = row.run;
        if (r.bad) {
          const mark = r.mark ?? "bad";
          return <StateChip state={markState(mark)} label={mark} title={markTitle(mark)} />;
        }
        const title = r.ready_at
          ? fmtTime(r.ready_at)
          : r.first_seen == null
            ? undefined
            : `first seen ${fmtTime(r.first_seen)}`;
        return <StateChip state={dataState(r)} title={title} />;
      },
    },
    summed("n_frames", "Frames", 90, (r) => r.n_frames),
    {
      field: "detectors",
      headerName: "Files",
      minWidth: 60,
      sortable: false,
      value: (row) =>
        (row.kind === "run" ? [row.run] : row.runs)
          .map((r) => Object.keys(r.detectors).join(" "))
          .join(", "),
      render: (row) => (
        <DetectorFiles runs={row.kind === "run" ? [row.run] : row.runs} detectors={detectors} />
      ),
    },
    {
      ...shared("notes", "Note", 80, (r) => r.notes),
      render: (row) => {
        const notes = distinct(
          (row.kind === "run" ? [row.run] : row.runs).flatMap((r) => (r.notes ? [r.notes] : [])),
        );
        if (!notes.length) return null;
        const text = notes.join(" · ");
        return (
          <Box
            component="span"
            title={notes.join("\n")}
            sx={{
              display: "inline-block",
              maxWidth: 220,
              overflow: "hidden",
              textOverflow: "ellipsis",
              whiteSpace: "nowrap",
              verticalAlign: "bottom",
            }}
          >
            {text}
          </Box>
        );
      },
    },
    shared("sample", "Sample", 100, (r) => sampleLabel(r.sample)),
    shared("chip", "Chip", 90, (r) => r.chip),
    {
      ...shared("tags", "Tags", 160, (r) => r.tags.join(", ")),
      render: (row) => {
        if (row.kind === "run") return <TagChips tags={row.run.tags} empty="" wrap={false} />;
        // The tags every run has, and a note if some have others
        const common = row.runs[0].tags.filter((t) => row.runs.every((r) => r.tags.includes(t)));
        const others = distinct(row.runs.flatMap((r) => r.tags)).filter((t) => !common.includes(t));
        return (
          <>
            <TagChips tags={common} empty="" wrap={false} />
            {others.length > 0 && (
              <Tooltip title={others.join(", ")}>
                <span>
                  <Muted> +some</Muted>
                </span>
              </Tooltip>
            )}
          </>
        );
      },
    },
    {
      field: "integrate",
      headerName: "Integrate",
      minWidth: 220,
      value: (row) => (row.kind === "run" ? (integrateSummary(row.run)?.state ?? "") : ""),
      render: (row) => (
        // One line per approach: a run's state, or a block's counts of them
        <Lines>
          {linesByApproach(row).map(([approach, lines]) => (
            <Box
              key={approach}
              component="span"
              sx={{ display: "inline-flex", gap: 0.5, alignItems: "baseline" }}
            >
              {row.kind === "run" ? (
                <StateChip state={lines[0].state} />
              ) : (
                counts(lines.map((l) => l.state)).map(([state, n]) => (
                  <StateChip key={state} state={state} label={`${n} ${state}`} />
                ))
              )}
              <Muted>{approach}</Muted>
            </Box>
          ))}
        </Lines>
      ),
    },
    {
      field: "hit_rate",
      headerName: "Hit rate",
      minWidth: 80,
      type: "number",
      value: hitRate,
      render: (row) => {
        const rate = hitRate(row);
        return rate == null ? null : `${(100 * rate).toFixed(rate < 0.1 ? 1 : 0)}%`;
      },
    },
    perApproach("hits", "Hits", 80, "n_hits"),
    perApproach("indexed", "Indexed", 80, "n_indexed_images"),
    perApproach("integrated", "Integrated", 90, "n_integrated"),
    {
      field: "xes",
      headerName: "XES",
      minWidth: 110,
      value: (row) => (row.kind === "run" ? (row.run.xes?.state ?? "") : ""),
      render: (row) => {
        if (row.kind === "run") {
          const job = row.run.xes;
          return job && <StateChip state={job.state} title={job.message ?? undefined} />;
        }
        const states = counts(row.runs.flatMap((r) => (r.xes ? [r.xes.state] : [])));
        return (
          <Box component="span" sx={{ display: "inline-flex", gap: 0.5 }}>
            {states.map(([state, n]) => (
              <StateChip key={state} state={state} label={`${n} ${state}`} />
            ))}
          </Box>
        );
      },
    },
    {
      field: "log",
      headerName: "",
      minWidth: 50,
      sortable: false,
      render: (row) => row.kind === "run" && row.run.job && <LogLink jobId={row.run.job.id} />,
    },
  ];
  // A run marked bad shows only its number, state and note
  return columns.map((c) =>
    BAD_ROW_COLUMNS.includes(c.field)
      ? c
      : {
          ...c,
          render: (row: DisplayRow) =>
            markedBad(row)
              ? null
              : c.render
                ? c.render(row)
                : // As DataTable shows a column without a render
                  String(
                    (c.value ? c.value(row) : (row as Record<string, unknown>)[c.field]) ?? "",
                  ),
        },
  );
}

const EMPTY = { sample: "", chip: "", notes: "" };
// The Sample menu's choice to clear the runs' sample (no real key starts with a space)
const NO_SAMPLE = " none";

const FOLD_KEY = "pal-runs-fold";
const HIDDEN_KEY = "pal-runs-show-hidden";

function storedFold(): boolean {
  try {
    return localStorage.getItem(FOLD_KEY) !== "false";
  } catch {
    return true;
  }
}

function storedShowHidden(): boolean {
  try {
    return localStorage.getItem(HIDDEN_KEY) === "true";
  } catch {
    return false;
  }
}

/** A text field's ✕ button, and Esc, both calling `onClear`. */
function clearable(value: string, onClear: () => void, start?: ReactNode) {
  return {
    onKeyDown: (e: KeyboardEvent) => {
      if (e.key === "Escape") onClear();
    },
    slotProps: {
      input: {
        startAdornment: start,
        endAdornment: value ? (
          <InputAdornment position="end">
            <IconButton aria-label="Clear" size="small" edge="end" onClick={onClear}>
              <ClearIcon fontSize="small" />
            </IconButton>
          </InputAdornment>
        ) : undefined,
      },
    },
  };
}

/** The runs a table row stands for. */
const rowRuns = (d: DisplayRow): number[] =>
  d.kind === "run" ? [d.run.run] : d.runs.map((r) => r.run);

/** Whether all, some or none of `runs` are selected. */
function checkedOf(runs: number[], selected: Set<number>): Checked {
  const n = runs.filter((r) => selected.has(r)).length;
  return n === 0 ? false : n === runs.length ? true : "some";
}

export default function Runs() {
  // Hidden runs count as bad but are off the list by default; the toggle
  // is what shows them, so they can be unmarked again
  const [showHidden, setShowHidden] = useState(storedShowHidden);
  const runs = useQuery({
    queryKey: ["runs", showHidden],
    queryFn: () =>
      call(
        client.GET("/api/runs", {
          params: { query: { include_hidden: showHidden } },
        }),
      ),
  });
  const config = useConfigOverview();
  const locked = useRunsLocked();
  const { who } = useWho();
  const notify = useNotify();
  const queryClient = useQueryClient();
  const [runsText, setRunsText] = useState("");
  const [fields, setFields] = useState(EMPTY);
  const [tags, setTags] = useState<string[]>([]);
  const [selected, setSelected] = useState<Set<number>>(() => new Set());
  // What was typed in the Runs box, which filters the list. Selecting rows
  // changes the Runs box but not this, so the list doesn't jump.
  const [filterText, setFilterText] = useState("");
  const [search, setSearch] = useState("");
  const rows = useMemo(() => runs.data ?? [], [runs.data]);
  const knownTags = useMemo(() => [...new Set(rows.flatMap((r) => r.tags))].sort(), [rows]);
  const { samples, sampleLabel } = useSampleDisplays();
  const shown = useMemo(() => {
    const inRuns = runFilter(filterText);
    return rows.filter(
      (r) =>
        (!inRuns || inRuns(r.run)) &&
        (!search.trim() ||
          matchesSearch(search.normalize("NFKC"), [
            r.run,
            r.sample,
            sampleLabel(r.sample).normalize("NFKC"),
            r.chip,
            ...r.tags,
            r.notes,
            r.mark,
            r.job?.state,
            r.job?.approach,
            integrateSummary(r)?.state,
            ...r.integrations.map((i) => i.approach),
          ])),
    );
  }, [rows, filterText, search, sampleLabel]);

  // Consecutive runs that look alike fold into one row, in the default order
  // only: sorting by a column shows every run.
  const [fold, setFold] = useState(storedFold);
  const [sort, setSort] = useState<Sort | null>(null);
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set());
  const folding = fold && sort === null;
  const display = useMemo((): DisplayRow[] => {
    const single = (r: RunRow, member = false): DisplayRow => ({
      kind: "run",
      id: r.run,
      run: r,
      member,
    });
    if (!folding) return shown.map((r) => single(r));
    return foldRuns(shown, foldKey).flatMap((block): DisplayRow[] => {
      if (block.length === 1) return [single(block[0])];
      const id = groupId(block);
      const open = expanded.has(id);
      return [
        { kind: "group", id, runs: block, expanded: open },
        ...(open ? block.map((r) => single(r, true)) : []),
      ];
    });
  }, [shown, folding, expanded]);
  const detectors = config.data?.detectors;
  const columns = useMemo(
    () =>
      makeColumns(
        (id) =>
          setExpanded((e) => {
            const next = new Set(e);
            if (!next.delete(id)) next.add(id);
            return next;
          }),
        detectors ?? [],
        sampleLabel,
      ),
    [detectors, sampleLabel],
  );
  // Ticking a block (or the header) selects all its runs, or clears them if
  // they were all selected already. Runs not shown keep their selection.
  const toggleRuns = (runs: number[]) => {
    const next = new Set(selected);
    const all = checkedOf(runs, selected) === true;
    for (const r of runs) {
      if (all) next.delete(r);
      else next.add(r);
    }
    setSelected(next);
    setRunsText(compressRuns(next));
  };
  const shownRuns = useMemo(() => shown.map((r) => r.run), [shown]);
  const selection: Selection<DisplayRow> = {
    checked: (d) => checkedOf(rowRuns(d), selected),
    onToggle: (d) => toggleRuns(rowRuns(d)),
    all: checkedOf(shownRuns, selected),
    onToggleAll: () => toggleRuns(shownRuns),
  };

  const typeRuns = (text: string) => {
    setRunsText(text);
    setFilterText(text);
    const inRuns = runFilter(text);
    setSelected(new Set(inRuns ? rows.filter((r) => inRuns(r.run)).map((r) => r.run) : []));
  };
  const clearRuns = () => typeRuns("");

  const done = (message: string) => {
    notify(message);
    queryClient.invalidateQueries();
  };
  // "-" in the Chip field removes the runs' chip, as "-tag" removes a tag
  const removeChip = fields.chip.trim() === "-";
  const annotate = useMutation({
    mutationFn: () =>
      call(
        client.POST("/api/annotate", {
          body: {
            runs: runsText,
            sample: fields.sample === NO_SAMPLE ? null : fields.sample || null,
            clear: [
              ...(fields.sample === NO_SAMPLE ? (["sample"] as const) : []),
              ...(removeChip ? (["chip"] as const) : []),
            ],
            chip: removeChip ? null : fields.chip || null,
            notes: fields.notes || null,
            add_tags: tags.filter((t) => !isRemoval(t)),
            remove_tags: tags.filter(isRemoval).map(bare),
            who,
          },
        }),
      ),
    onSuccess: (r) => {
      setFields(EMPTY);
      setTags([]);
      done(
        r.runs.length
          ? `Annotated ${plural(r.runs.length, "run")}${r.auto ? ", and new runs will be" : ""}`
          : "New runs will be annotated",
      );
    },
  });
  // Marked runs are never processed; the mark says why
  const [markMenu, setMarkMenu] = useState<HTMLElement | null>(null);
  const mark = useMutation({
    mutationFn: (value: string | null) =>
      call(client.POST("/api/mark", { body: { runs: runsText, mark: value, who } })),
    onSuccess: (r, value) =>
      done(`${plural(r.runs.length, "run")} ${value ? `marked ${value}` : "unmarked"}`),
  });
  const unconfirm = useMutation({
    mutationFn: () => call(client.POST("/api/unconfirm", { body: { runs: runsText } })),
    onSuccess: (r) => done(`Unconfirmed ${plural(r.runs.length, "run")}`),
  });
  // Run a stage again for the runs, even those done with their current inputs
  const [rerunMenu, setRerunMenu] = useState<HTMLElement | null>(null);
  const rerun = useQueue();
  const error = annotate.error ?? mark.error ?? unconfirm.error ?? rerun.error;
  const set = (key: keyof typeof EMPTY) => (e: { target: { value: string } }) =>
    setFields((f) => ({ ...f, [key]: e.target.value }));

  return (
    <>
      <PageTitle>Runs</PageTitle>
      <RunsLockedAlert what="annotated, marked or unconfirmed" />
      <Paper
        variant="outlined"
        component="form"
        onSubmit={(e) => {
          e.preventDefault();
          if (!locked) annotate.mutate();
        }}
        sx={{
          p: 1.5,
          mb: 2,
          display: "flex",
          gap: 1,
          // One row on a normal screen: the text fields shrink first
          flexWrap: { xs: "wrap", lg: "nowrap" },
          // Top-align so the Runs helper text doesn't push its input up; the
          // buttons sit in boxes as tall as a (small) input to stay centred on it.
          alignItems: "flex-start",
          "& > .buttons": {
            height: 40,
            display: "flex",
            alignItems: "center",
            gap: 1,
            flexShrink: 0,
            whiteSpace: "nowrap",
          },
        }}
      >
        <TextField
          label="Runs"
          placeholder="2362-2387, 2400"
          value={runsText}
          onChange={(e) => typeRuns(e.target.value)}
          required
          helperText={locked ? "or select rows" : "or select rows; 156- = new runs too"}
          {...clearable(runsText, clearRuns)}
          sx={{ flex: "0 1 170px", minWidth: 120 }}
        />
        {!locked && (
          <>
            <TextField
              select
              label="Sample"
              value={fields.sample}
              onChange={set("sample")}
              sx={{ flex: "0 1 180px", minWidth: 120 }}
            >
              <MenuItem value="">
                <em>(unchanged)</em>
              </MenuItem>
              <MenuItem value={NO_SAMPLE}>
                <em>No sample</em>
              </MenuItem>
              {[...samples].map(([key, sample]) => (
                <MenuItem key={key} value={key}>
                  {sample.label}
                </MenuItem>
              ))}
            </TextField>
            <TextField
              label="Chip"
              value={fields.chip}
              onChange={set("chip")}
              helperText="- to remove"
              sx={{ flex: "0 1 100px", minWidth: 70 }}
            />
            <TagsInput
              value={tags}
              onChange={setTags}
              options={knownTags}
              allowRemove
              placeholder="tag, or -tag to remove"
              // As wide as its pills, on one line: Notes gives way
              sx={{
                flex: "0 0 auto",
                minWidth: 180,
                "& .MuiAutocomplete-inputRoot": { flexWrap: "nowrap" },
              }}
            />
            <TextField
              label="Notes"
              value={fields.notes}
              onChange={set("notes")}
              sx={{ flex: "1 1 200px", minWidth: 80 }}
            />
            <Box className="buttons">
              <Button type="submit" variant="contained" disabled={!runsText || annotate.isPending}>
                Annotate
              </Button>
            </Box>
          </>
        )}
        <Box className="buttons" sx={{ ml: "auto" }}>
          {!locked && (
            <>
              <Button
                variant="outlined"
                disabled={!runsText || mark.isPending}
                endIcon={<ArrowDropDownIcon />}
                onClick={(e) => setMarkMenu(e.currentTarget)}
              >
                Mark
              </Button>
              <Menu anchorEl={markMenu} open={!!markMenu} onClose={() => setMarkMenu(null)}>
                <ListSubheader sx={{ lineHeight: 2.5 }}>Not for processing:</ListSubheader>
                {(config.data?.run_marks ?? []).map((m) => (
                  <MenuItem
                    key={m}
                    title={
                      m === "hidden"
                        ? "The run counts as bad, and is kept off the list unless Show hidden is on."
                        : undefined
                    }
                    onClick={() => {
                      setMarkMenu(null);
                      mark.mutate(m);
                    }}
                  >
                    {m}
                  </MenuItem>
                ))}
                <Divider />
                <MenuItem
                  onClick={() => {
                    setMarkMenu(null);
                    mark.mutate(null);
                  }}
                >
                  Unmark
                </MenuItem>
              </Menu>
            </>
          )}
          <Button
            variant="outlined"
            disabled={!runsText || rerun.pending}
            endIcon={<ArrowDropDownIcon />}
            onClick={(e) => setRerunMenu(e.currentTarget)}
          >
            Rerun
          </Button>
          <Menu anchorEl={rerunMenu} open={!!rerunMenu} onClose={() => setRerunMenu(null)}>
            <ListSubheader sx={{ lineHeight: 2.5 }}>
              Queue again, even if done with current inputs:
            </ListSubheader>
            {(
              [
                ["integrate", "Integrate"],
                ["characterise", "Characterise"],
                ["xes", "XES"],
              ] as const
            ).map(([stage, label]) => (
              <MenuItem
                key={stage}
                onClick={() => {
                  setRerunMenu(null);
                  rerun.queue({ kind: "resubmit", stage, runs: runsText, force: true });
                }}
              >
                {label}
              </MenuItem>
            ))}
          </Menu>
          {!locked && (
            <Tooltip title="Send back to Pending: no new jobs until confirmed again, and out of its datasets. Results are kept.">
              <span>
                <Button variant="outlined" disabled={!runsText} onClick={() => unconfirm.mutate()}>
                  Unconfirm
                </Button>
              </span>
            </Tooltip>
          )}
        </Box>
      </Paper>
      <ErrorAlert error={error} />
      <AutoAnnotationBanner />
      <ErrorAlert error={runs.error} title="Not refreshed:" />
      <Box sx={{ display: "flex", alignItems: "center", gap: 2, mb: 1 }}>
        <TextField
          placeholder="Search: run, sample, chip, tag, notes…"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          sx={{ width: 360 }}
          {...clearable(
            search,
            () => setSearch(""),
            <InputAdornment position="start">
              <SearchIcon fontSize="small" />
            </InputAdornment>,
          )}
        />
        <FormControlLabel
          control={
            <Switch
              checked={fold}
              onChange={(e) => {
                setFold(e.target.checked);
                try {
                  localStorage.setItem(FOLD_KEY, String(e.target.checked));
                } catch {
                  // no storage: the setting lasts for this page only
                }
              }}
            />
          }
          label={
            <Tooltip title="Show consecutive runs on the same chip as one row, and runs with no chip when their sample, tags and state match. Sorting by a column shows every run.">
              <span>Fold runs</span>
            </Tooltip>
          }
        />
        <FormControlLabel
          control={
            <Switch
              checked={showHidden}
              onChange={(e) => {
                setShowHidden(e.target.checked);
                try {
                  localStorage.setItem(HIDDEN_KEY, String(e.target.checked));
                } catch {
                  // no storage: the setting lasts for this page only
                }
              }}
            />
          }
          label={
            <Tooltip title="Show runs marked hidden: they count as bad, but are kept off the list by default.">
              <span>Show hidden</span>
            </Tooltip>
          }
        />
        {shown.length !== rows.length && (
          <Muted>
            showing {shown.length} of {plural(rows.length, "run")}
          </Muted>
        )}
      </Box>
      <DataTable
        rows={display}
        columns={columns}
        getRowId={(d) => d.id}
        loading={runs.isPending}
        selection={selection}
        sort={sort}
        onSortChange={setSort}
        rowSx={(d) => ({
          ...(d.kind === "group" ? { bgcolor: "action.hover" } : {}),
          ...(markedBad(d) ? BAD_ROW_SX : {}),
        })}
        noRows={
          rows.length
            ? "No runs match"
            : `No runs seen yet in ${config.data?.data_paths.join(" or ") ?? "the data directories"}`
        }
      />
    </>
  );
}
