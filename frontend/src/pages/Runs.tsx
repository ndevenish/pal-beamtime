import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import MenuItem from "@mui/material/MenuItem";
import Paper from "@mui/material/Paper";
import TextField from "@mui/material/TextField";
import Tooltip from "@mui/material/Tooltip";
import { DataGrid, type GridColDef, type GridRowSelectionModel } from "@mui/x-data-grid";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { call, client, type Schemas } from "../api/client";
import { useConfigOverview } from "../api/queries";
import { ErrorAlert, Link, LogLink, Muted, PageTitle, StateChip } from "../components/common";
import { useNotify } from "../components/notify";
import { TagChips, TagsInput } from "../components/TagsInput";
import { bare, compressRuns, fmtTime, isRemoval, plural } from "../format";
import { useWho } from "../who";

type RunRow = Schemas["RunSummary"];

const stat = (row: RunRow, key: string): number | null => {
  const value = row.job?.stats?.[key];
  return typeof value === "number" ? value : null;
};

const columns: GridColDef<RunRow>[] = [
  {
    field: "run",
    headerName: "Run",
    width: 110,
    type: "number",
    align: "left",
    headerAlign: "left",
    renderCell: ({ row }) => (
      <>
        <Link to={`/runs/${row.run}`}>{row.run}</Link> {row.bad && <StateChip state="bad" />}
      </>
    ),
  },
  {
    field: "ready_at",
    headerName: "Data",
    width: 90,
    valueGetter: (_, row) => (row.ready_at ? "ready" : "arriving"),
    renderCell: ({ row }) =>
      row.ready_at ? (
        <StateChip state="ready" title={fmtTime(row.ready_at)} />
      ) : (
        <StateChip state="arriving" title={`first seen ${fmtTime(row.first_seen)}`} />
      ),
  },
  { field: "n_frames", headerName: "Frames", type: "number", width: 80 },
  {
    field: "detectors",
    headerName: "Files",
    width: 140,
    sortable: false,
    valueGetter: (_, row) =>
      Object.entries(row.detectors)
        .map(([det, n]) => (n > 1 ? `${det}×${n}` : det))
        .join(" "),
  },
  { field: "sample", headerName: "Sample", width: 100 },
  { field: "chip", headerName: "Chip", width: 90 },
  {
    field: "tags",
    headerName: "Tags",
    width: 160,
    valueGetter: (_, row) => row.tags.join(", "),
    renderCell: ({ row }) => <TagChips tags={row.tags} empty="" />,
  },
  {
    field: "confirmed_at",
    headerName: "Confirmed",
    width: 130,
    valueGetter: (_, row) => row.confirmed_at ?? (row.ready_at && !row.bad ? 0 : null),
    renderCell: ({ row }) =>
      row.confirmed_at ? (
        <Tooltip title={row.confirmed_by ?? ""}>
          <span>{fmtTime(row.confirmed_at)}</span>
        </Tooltip>
      ) : row.ready_at && !row.bad ? (
        <Link to="/pending">pending</Link>
      ) : null,
  },
  {
    field: "integrate",
    headerName: "Integrate",
    width: 190,
    valueGetter: (_, row) => row.job?.state ?? "",
    renderCell: ({ row }) =>
      row.job && (
        <>
          <StateChip state={row.job.state} /> <Muted>{row.job.approach}</Muted>
        </>
      ),
  },
  {
    field: "hits",
    headerName: "Hits",
    type: "number",
    width: 80,
    valueGetter: (_, r) => stat(r, "n_hits"),
  },
  {
    field: "indexed",
    headerName: "Indexed",
    type: "number",
    width: 80,
    valueGetter: (_, r) => stat(r, "n_indexed_images"),
  },
  {
    field: "integrated",
    headerName: "Integrated",
    type: "number",
    width: 90,
    valueGetter: (_, r) => stat(r, "n_integrated"),
  },
  {
    field: "log",
    headerName: "",
    width: 50,
    sortable: false,
    filterable: false,
    renderCell: ({ row }) => row.job && <LogLink jobId={row.job.id} />,
  },
];

const EMPTY = { sample: "", chip: "", notes: "" };

function selectedRuns(model: GridRowSelectionModel, rows: RunRow[]): number[] {
  const ids = [...model.ids].map(Number);
  return model.type === "include" ? ids : rows.map((r) => r.run).filter((r) => !model.ids.has(r));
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
  const [selection, setSelection] = useState<GridRowSelectionModel>({
    type: "include",
    ids: new Set(),
  });
  const rows = useMemo(() => runs.data ?? [], [runs.data]);
  const knownTags = useMemo(() => [...new Set(rows.flatMap((r) => r.tags))].sort(), [rows]);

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
          onChange={(e) => setRunsText(e.target.value)}
          required
          helperText="or select rows below"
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
      <DataGrid
        rows={rows}
        getRowId={(r) => r.run}
        columns={columns}
        loading={runs.isPending}
        checkboxSelection
        disableRowSelectionOnClick
        rowSelectionModel={selection}
        onRowSelectionModelChange={(model) => {
          setSelection(model);
          setRunsText(compressRuns(selectedRuns(model, rows)));
        }}
        density="compact"
        autoHeight
        initialState={{ pagination: { paginationModel: { pageSize: 100 } } }}
        pageSizeOptions={[25, 50, 100]}
        localeText={{
          noRowsLabel: `No runs seen yet in ${config.data?.data_paths.join(" or ") ?? "the data directories"}`,
        }}
        sx={{ bgcolor: "background.paper" }}
      />
    </>
  );
}
