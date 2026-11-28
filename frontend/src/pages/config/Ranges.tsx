import Alert from "@mui/material/Alert";
import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import IconButton from "@mui/material/IconButton";
import Table from "@mui/material/Table";
import TableBody from "@mui/material/TableBody";
import TableCell from "@mui/material/TableCell";
import TableHead from "@mui/material/TableHead";
import TableRow from "@mui/material/TableRow";
import TextField from "@mui/material/TextField";
import Typography from "@mui/material/Typography";
import DeleteIcon from "@mui/icons-material/DeleteOutlined";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useParams } from "react-router";
import { call, client, type Schemas } from "../../api/client";
import { ErrorAlert, Loaded, Muted, PageTitle, SectionTitle } from "../../components/common";
import { CheckButton, useConfigEdit } from "../../components/configEdit";
import NotFound from "../NotFound";

type Kind = Schemas["RangesPage"]["kind"];
type Page = Schemas["RangesPage"];

const KINDS: Record<
  Kind,
  { title: string; value: string; what: string; placeholder?: string; changeHint: string }
> = {
  geometry: {
    title: "Geometry",
    value: "File",
    what: "reference geometry (.expt)",
    changeHint: "The usual change after re-refining geometry mid-beamtime",
  },
  mask: {
    title: "Mask",
    value: "File",
    what: "mask (.mask)",
    changeHint: "The usual change after making a new mask mid-beamtime",
  },
  distance: {
    title: "Detector distance",
    value: "Distance (mm)",
    what: "measured sample–detector distance",
    placeholder: "e.g. 147.5",
    changeHint: "The usual change after moving the detector",
  },
  xes_calibration: {
    title: "XES calibration",
    value: "File",
    what: "XES calibration (xes.toml)",
    changeHint:
      "Usually done from the XES calibration page, which makes the calibration from a foil run",
  },
};

function SplitForm({ page }: { page: Page }) {
  const [start, setStart] = useState(page.last_run != null ? String(page.last_run + 1) : "");
  const [end, setEnd] = useState("");
  const [path, setPath] = useState("");
  const edit = useConfigEdit(() => setPath(""));
  return (
    <>
      <Box
        component="form"
        onSubmit={(e) => {
          e.preventDefault();
          edit.check(() =>
            call(
              client.POST("/api/config/ranges/{kind}/split/preview", {
                params: { path: { kind: page.kind } },
                body: {
                  base_hash: page.base_hash,
                  start: Number(start),
                  end: end.trim() ? Number(end) : null,
                  path,
                },
              }),
            ),
          );
        }}
      >
        <ErrorAlert error={edit.error} title="Not saved." />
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
          <TextField
            label={KINDS[page.kind].value}
            required
            value={path}
            placeholder={KINDS[page.kind].placeholder}
            onChange={(e) => setPath(e.target.value)}
            slotProps={page.kind === "distance" ? { htmlInput: { inputMode: "decimal" } } : {}}
            sx={page.kind === "distance" ? { width: 160 } : { flexGrow: 1, minWidth: 360 }}
          />
          <CheckButton checking={edit.checking} />
        </Box>
      </Box>
      {edit.dialog}
    </>
  );
}

function TableForm({ page }: { page: Page }) {
  // Newest runs first, with an empty row on top for the next range. The
  // server sorts the rows by run when it saves, so the file stays ascending.
  const [rows, setRows] = useState<[string, string][]>(() => [
    ["", ""],
    ...page.rows.map((r): [string, string] => [r.range, r.path]).reverse(),
  ]);
  const info = new Map(page.rows.map((r) => [r.range, r]));
  const edit = useConfigEdit();
  const setCell = (i: number, j: 0 | 1, value: string) =>
    setRows(
      rows.map((row, k) =>
        k === i ? ((j === 0 ? [value, row[1]] : [row[0], value]) as [string, string]) : row,
      ),
    );
  return (
    <>
      <Box
        component="form"
        onSubmit={(e) => {
          e.preventDefault();
          edit.check(() =>
            call(
              client.POST("/api/config/ranges/{kind}/preview", {
                params: { path: { kind: page.kind } },
                body: { base_hash: page.base_hash, rows },
              }),
            ),
          );
        }}
      >
        <ErrorAlert error={edit.error} title="Not saved." />
        <Table>
          <TableHead>
            <TableRow>
              <TableCell sx={{ width: "14em" }}>Runs</TableCell>
              <TableCell>{KINDS[page.kind].value}</TableCell>
              <TableCell sx={{ width: "12em" }}>Covers</TableCell>
              <TableCell sx={{ width: 48 }} />
            </TableRow>
          </TableHead>
          <TableBody>
            {rows.map(([range, path], i) => {
              const known = info.get(range);
              return (
                <TableRow key={i}>
                  <TableCell>
                    <TextField
                      fullWidth
                      value={range}
                      placeholder={range ? undefined : "e.g. 2000-"}
                      onChange={(e) => setCell(i, 0, e.target.value)}
                    />
                  </TableCell>
                  <TableCell>
                    <TextField
                      fullWidth
                      value={path}
                      placeholder={path ? undefined : KINDS[page.kind].placeholder}
                      onChange={(e) => setCell(i, 1, e.target.value)}
                    />
                  </TableCell>
                  <TableCell>
                    {known && (
                      <Muted>
                        {known.covered} runs
                        {!known.exists && (
                          <Typography component="span" color="error" sx={{ fontSize: "inherit" }}>
                            {" "}
                            · file not found
                          </Typography>
                        )}
                      </Muted>
                    )}
                  </TableCell>
                  <TableCell>
                    <IconButton
                      aria-label="Remove row"
                      size="small"
                      onClick={() => setRows(rows.filter((_, k) => k !== i))}
                    >
                      <DeleteIcon fontSize="small" />
                    </IconButton>
                  </TableCell>
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
        <Box sx={{ display: "flex", gap: 1, mt: 1 }}>
          <Button onClick={() => setRows([["", ""], ...rows])}>Add a row</Button>
          <CheckButton checking={edit.checking} />
        </Box>
      </Box>
      {edit.dialog}
    </>
  );
}

export default function Ranges() {
  const kind = useParams().kind as Kind;
  const valid = kind in KINDS;
  const page = useQuery({
    queryKey: ["config", "ranges", kind],
    queryFn: () => call(client.GET("/api/config/ranges/{kind}", { params: { path: { kind } } })),
    enabled: valid,
    // The forms are keyed on the file's hash: don't reset them under someone typing
    refetchOnWindowFocus: false,
    meta: { live: false },
  });
  if (!valid) return <NotFound />;
  return (
    <Loaded query={page}>
      {(p) => (
        <>
          <PageTitle
            sub={
              <>
                Which {KINDS[kind].what} each run is processed with.
                {kind === "distance" &&
                  " It is written into the NeXus file made from the Rayonix data, in place of the distance the file records; a refined reference geometry still overrides it."}{" "}
                Ranges are <code>N</code>, <code>N-M</code> or open-ended <code>N-</code>, and may
                not overlap.{" "}
                {p.rows.length
                  ? kind === "xes_calibration"
                    ? "Runs outside all ranges get no XES spectra."
                    : "Every processed run must be covered: runs outside all ranges can't be confirmed."
                  : kind === "distance"
                    ? "The table is empty, so each run uses the distance recorded in its file."
                    : kind === "xes_calibration"
                      ? "The table is empty, so no run gets XES spectra."
                      : "The table is empty, so runs are processed without one."}
              </>
            }
          >
            {KINDS[kind].title} by run
          </PageTitle>
          {p.n_uncovered > 0 && (
            <Alert severity={kind === "xes_calibration" ? "warning" : "error"} sx={{ mb: 2 }}>
              {p.n_uncovered} runs seen so far are not covered: {p.uncovered}
            </Alert>
          )}
          <SectionTitle>New {KINDS[kind].what} from a run onwards</SectionTitle>
          <Typography color="text.secondary" sx={{ mb: 1.5 }}>
            {KINDS[kind].changeHint}: adds a row to the table below, cutting back the ranges it
            overlaps to make room.
          </Typography>
          {/* Keyed on the kind as well: the file's hash is the same for every kind,
              so moving between kinds would otherwise keep the last kind's rows */}
          <SplitForm key={`split-${kind}-${p.base_hash}`} page={p} />
          <SectionTitle>Edit the table</SectionTitle>
          <Typography color="text.secondary" sx={{ mb: 1 }}>
            Remove a row, or clear both its cells, to drop it.
          </Typography>
          <TableForm key={`table-${kind}-${p.base_hash}`} page={p} />
        </>
      )}
    </Loaded>
  );
}
