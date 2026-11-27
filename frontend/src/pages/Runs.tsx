import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import FormControlLabel from "@mui/material/FormControlLabel";
import IconButton from "@mui/material/IconButton";
import InputAdornment from "@mui/material/InputAdornment";
import MenuItem from "@mui/material/MenuItem";
import Paper from "@mui/material/Paper";
import Switch from "@mui/material/Switch";
import TextField from "@mui/material/TextField";
import Tooltip from "@mui/material/Tooltip";
import {
  DataGrid,
  type GridColDef,
  type GridRowId,
  type GridRowSelectionModel,
  type GridSortModel,
} from "@mui/x-data-grid";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import ChevronRightIcon from "@mui/icons-material/ChevronRight";
import ClearIcon from "@mui/icons-material/Clear";
import ExpandMoreIcon from "@mui/icons-material/ExpandMore";
import SearchIcon from "@mui/icons-material/Search";
import { useMemo, useState, type KeyboardEvent, type ReactNode } from "react";
import { call, client, type Schemas } from "../api/client";
import { useConfigOverview } from "../api/queries";
import { ErrorAlert, Link, LogLink, Muted, PageTitle, StateChip } from "../components/common";
import { useNotify } from "../components/notify";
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
import { counts, foldKey, foldRuns, groupId, sum } from "./runGroups";

type RunRow = Schemas["RunSummary"];

/** A row of the table: one run (perhaps shown inside an unfolded block), or a block. */
type DisplayRow =
  | { kind: "run"; id: number; run: RunRow; member: boolean }
  | { kind: "group"; id: string; runs: RunRow[]; expanded: boolean };

const stat = (row: RunRow, key: string): number | null => {
  const value = row.job?.stats?.[key];
  return typeof value === "number" ? value : null;
};

const detectorText = (row: RunRow) =>
  Object.entries(row.detectors)
    .map(([det, n]) => (n > 1 ? `${det}×${n}` : det))
    .join(" ");

/** The Runs table's columns; `toggle` folds or unfolds a block. */
function makeColumns(toggle: (id: string) => void): GridColDef<DisplayRow>[] {
  // A column whose value is the run's, or for a block what its runs share
  const shared = (
    field: string,
    headerName: string,
    width: number,
    value: (r: RunRow) => string | null | undefined,
  ): GridColDef<DisplayRow> => ({
    field,
    headerName,
    width,
    valueGetter: (_, row) => value(row.kind === "run" ? row.run : row.runs[0]),
  });
  // A number column, summed over a block
  const summed = (
    field: string,
    headerName: string,
    width: number,
    value: (r: RunRow) => number | null | undefined,
  ): GridColDef<DisplayRow> => ({
    field,
    headerName,
    width,
    type: "number",
    valueGetter: (_, row) => (row.kind === "run" ? value(row.run) : sum(row.runs.map(value))),
  });
  return [
    {
      field: "run",
      headerName: "Run",
      width: 150,
      type: "number",
      align: "left",
      headerAlign: "left",
      valueGetter: (_, row) => (row.kind === "run" ? row.run.run : row.runs[0].run),
      renderCell: ({ row }) => {
        if (row.kind === "run") {
          return (
            <Box component="span" sx={{ pl: row.member ? 4 : 0 }}>
              <Link to={`/runs/${row.run.run}`}>{row.run.run}</Link>{" "}
              {row.run.bad && <StateChip state="bad" />}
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
            {compressRuns(runs)} <Muted>({row.runs.length})</Muted>{" "}
            {row.runs[0].bad && <StateChip state="bad" />}
          </Box>
        );
      },
    },
    {
      field: "ready_at",
      headerName: "Data",
      width: 90,
      valueGetter: (_, row) =>
        (row.kind === "run" ? row.run : row.runs[0]).ready_at ? "ready" : "arriving",
      renderCell: ({ row }) => {
        if (row.kind === "group") {
          return <StateChip state={row.runs[0].ready_at ? "ready" : "arriving"} />;
        }
        const r = row.run;
        return r.ready_at ? (
          <StateChip state="ready" title={fmtTime(r.ready_at)} />
        ) : (
          <StateChip state="arriving" title={`first seen ${fmtTime(r.first_seen)}`} />
        );
      },
    },
    summed("n_frames", "Frames", 90, (r) => r.n_frames),
    { ...shared("detectors", "Files", 140, detectorText), sortable: false },
    shared("sample", "Sample", 100, (r) => r.sample),
    shared("chip", "Chip", 90, (r) => r.chip),
    {
      ...shared("tags", "Tags", 160, (r) => r.tags.join(", ")),
      renderCell: ({ row }) => (
        <TagChips tags={(row.kind === "run" ? row.run : row.runs[0]).tags} empty="" />
      ),
    },
    {
      field: "confirmed_at",
      headerName: "Confirmed",
      width: 130,
      valueGetter: (_, row) => {
        const r = row.kind === "run" ? row.run : row.runs[0];
        return r.confirmed_at ?? (r.ready_at && !r.bad ? 0 : null);
      },
      renderCell: ({ row }) => {
        const r = row.kind === "run" ? row.run : row.runs[0];
        if (r.confirmed_at) {
          return row.kind === "group" ? (
            <Muted>confirmed</Muted>
          ) : (
            <Tooltip title={r.confirmed_by ?? ""}>
              <span>{fmtTime(r.confirmed_at)}</span>
            </Tooltip>
          );
        }
        return r.ready_at && !r.bad ? <Link to="/pending">pending</Link> : null;
      },
    },
    {
      field: "integrate",
      headerName: "Integrate",
      width: 220,
      valueGetter: (_, row) => (row.kind === "run" ? (row.run.job?.state ?? "") : ""),
      renderCell: ({ row }) => {
        if (row.kind === "run") {
          const job = row.run.job;
          return (
            job && (
              <>
                <StateChip state={job.state} /> <Muted>{job.approach}</Muted>
              </>
            )
          );
        }
        const states = counts(row.runs.flatMap((r) => (r.job ? [r.job.state] : [])));
        const approaches = new Set(row.runs.flatMap((r) => (r.job ? [r.job.approach] : [])));
        return (
          <Box component="span" sx={{ display: "inline-flex", gap: 0.5, alignItems: "baseline" }}>
            {states.map(([state, n]) => (
              <StateChip key={state} state={state} label={`${n} ${state}`} />
            ))}
            {approaches.size === 1 && <Muted>{[...approaches][0]}</Muted>}
          </Box>
        );
      },
    },
    summed("hits", "Hits", 80, (r) => stat(r, "n_hits")),
    summed("indexed", "Indexed", 80, (r) => stat(r, "n_indexed_images")),
    summed("integrated", "Integrated", 90, (r) => stat(r, "n_integrated")),
    {
      field: "log",
      headerName: "",
      width: 50,
      sortable: false,
      filterable: false,
      renderCell: ({ row }) =>
        row.kind === "run" && row.run.job && <LogLink jobId={row.run.job.id} />,
    },
  ];
}

const EMPTY = { sample: "", chip: "", notes: "" };

const FOLD_KEY = "pal-runs-fold";

function storedFold(): boolean {
  try {
    return localStorage.getItem(FOLD_KEY) !== "false";
  } catch {
    return true;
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

/** The table's selection: the selected runs shown as rows, and every block all of whose runs are selected. */
function gridSelection(display: DisplayRow[], selected: Set<number>): GridRowSelectionModel {
  const ids = new Set<GridRowId>();
  for (const d of display) {
    if (d.kind === "run" ? selected.has(d.run.run) : d.runs.every((r) => selected.has(r.run))) {
      ids.add(d.id);
    }
  }
  return { type: "include", ids };
}

/**
 * The runs selected after the table changed its selection from `before` to
 * `model`. Ticking a block selects all its runs; runs not shown keep theirs.
 */
function applySelection(
  display: DisplayRow[],
  selected: Set<number>,
  before: GridRowSelectionModel,
  model: GridRowSelectionModel,
): Set<number> {
  const has = (id: GridRowId) => (model.type === "include") === model.ids.has(id);
  const next = new Set(selected);
  for (const d of display) {
    if (d.kind === "run") {
      if (has(d.id)) next.add(d.run.run);
      else next.delete(d.run.run);
    }
  }
  // After the runs, so a block's tick wins over its unfolded runs' rows
  for (const d of display) {
    if (d.kind === "group" && has(d.id) !== before.ids.has(d.id)) {
      for (const r of d.runs) {
        if (has(d.id)) next.add(r.run);
        else next.delete(r.run);
      }
    }
  }
  return next;
}

export default function Runs() {
  const runs = useQuery({
    queryKey: ["runs"],
    queryFn: () => call(client.GET("/api/runs")),
  });
  const config = useConfigOverview();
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
  const sampleNames = useMemo(
    () => new Map(config.data?.samples.map((s) => [s.key, s.name])),
    [config.data],
  );
  const shown = useMemo(() => {
    const inRuns = runFilter(filterText);
    return rows.filter(
      (r) =>
        (!inRuns || inRuns(r.run)) &&
        (!search.trim() ||
          matchesSearch(search, [
            r.run,
            r.sample,
            r.sample && sampleNames.get(r.sample),
            r.chip,
            ...r.tags,
            r.notes,
            r.job?.state,
            r.job?.approach,
          ])),
    );
  }, [rows, filterText, search, sampleNames]);

  // Consecutive runs that look alike fold into one row, in the default order
  // only: sorting by a column shows every run.
  const [fold, setFold] = useState(storedFold);
  const [sortModel, setSortModel] = useState<GridSortModel>([]);
  const [expanded, setExpanded] = useState<Set<string>>(() => new Set());
  const folding = fold && sortModel.length === 0;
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
  const columns = useMemo(
    () =>
      makeColumns((id) =>
        setExpanded((e) => {
          const next = new Set(e);
          if (!next.delete(id)) next.add(id);
          return next;
        }),
      ),
    [],
  );
  const selection = useMemo(() => gridSelection(display, selected), [display, selected]);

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
  const annotate = useMutation({
    mutationFn: () =>
      call(
        client.POST("/api/annotate", {
          body: {
            runs: runsText,
            sample: fields.sample || null,
            chip: fields.chip || null,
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
      done(`Annotated ${plural(r.runs.length, "run")}`);
    },
  });
  const markBad = useMutation({
    mutationFn: (bad: boolean) => call(client.POST("/api/bad", { body: { runs: runsText, bad } })),
    onSuccess: (r, bad) =>
      done(`${plural(r.runs.length, "run")} ${bad ? "marked" : "unmarked"} bad`),
  });
  const unconfirm = useMutation({
    mutationFn: () => call(client.POST("/api/unconfirm", { body: { runs: runsText } })),
    onSuccess: (r) => done(`Unconfirmed ${plural(r.runs.length, "run")}`),
  });
  const error = annotate.error ?? markBad.error ?? unconfirm.error;
  const set = (key: keyof typeof EMPTY) => (e: { target: { value: string } }) =>
    setFields((f) => ({ ...f, [key]: e.target.value }));

  return (
    <>
      <PageTitle>Runs</PageTitle>
      <Paper
        variant="outlined"
        component="form"
        onSubmit={(e) => {
          e.preventDefault();
          annotate.mutate();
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
          helperText="or select rows below"
          {...clearable(runsText, clearRuns)}
          sx={{ flex: "0 1 170px", minWidth: 120 }}
        />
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
          {config.data?.samples.map((s) => (
            <MenuItem key={s.key} value={s.key}>
              {s.key} · {s.name}
            </MenuItem>
          ))}
        </TextField>
        <TextField
          label="Chip"
          value={fields.chip}
          onChange={set("chip")}
          sx={{ flex: "0 1 100px", minWidth: 70 }}
        />
        <TagsInput
          value={tags}
          onChange={setTags}
          options={knownTags}
          allowRemove
          placeholder="tag, or -tag to remove"
          sx={{ flex: "1 1 180px", minWidth: 120, maxWidth: 360 }}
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
        <Box className="buttons" sx={{ ml: "auto" }}>
          <Button variant="outlined" disabled={!runsText} onClick={() => markBad.mutate(true)}>
            Mark bad
          </Button>
          <Button variant="outlined" disabled={!runsText} onClick={() => markBad.mutate(false)}>
            Unmark bad
          </Button>
          <Tooltip title="Send back to Pending: no new jobs until confirmed again, and out of its datasets. Results are kept.">
            <span>
              <Button variant="outlined" disabled={!runsText} onClick={() => unconfirm.mutate()}>
                Unconfirm
              </Button>
            </span>
          </Tooltip>
        </Box>
      </Paper>
      <ErrorAlert error={error} />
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
            <Tooltip title="Show consecutive runs with the same sample, chip, tags and state as one row. Sorting by a column shows every run.">
              <span>Fold runs</span>
            </Tooltip>
          }
        />
        {shown.length !== rows.length && (
          <Muted>
            showing {shown.length} of {plural(rows.length, "run")}
          </Muted>
        )}
      </Box>
      <DataGrid
        rows={display}
        columns={columns}
        loading={runs.isPending}
        checkboxSelection
        disableRowSelectionOnClick
        rowSelectionModel={selection}
        onRowSelectionModelChange={(model) => {
          const next = applySelection(display, selected, selection, model);
          setSelected(next);
          setRunsText(compressRuns(next));
        }}
        sortModel={sortModel}
        onSortModelChange={setSortModel}
        getRowClassName={({ row }) => (row.kind === "group" ? "run-block" : "")}
        density="compact"
        autoHeight
        initialState={{ pagination: { paginationModel: { pageSize: 100 } } }}
        pageSizeOptions={[25, 50, 100]}
        localeText={{
          noRowsLabel: rows.length
            ? "No runs match"
            : `No runs seen yet in ${config.data?.data_paths.join(" or ") ?? "the data directories"}`,
        }}
        sx={{
          bgcolor: "background.paper",
          "& .run-block": { bgcolor: "action.hover" },
        }}
      />
    </>
  );
}
