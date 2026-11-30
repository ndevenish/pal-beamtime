import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import Checkbox from "@mui/material/Checkbox";
import Collapse from "@mui/material/Collapse";
import FormControlLabel from "@mui/material/FormControlLabel";
import Paper from "@mui/material/Paper";
import Table from "@mui/material/Table";
import TableBody from "@mui/material/TableBody";
import TableCell from "@mui/material/TableCell";
import TableHead from "@mui/material/TableHead";
import TableRow from "@mui/material/TableRow";
import TextField from "@mui/material/TextField";
import Typography from "@mui/material/Typography";
import { useQuery } from "@tanstack/react-query";
import { Fragment, useState } from "react";
import { call, client, type Schemas } from "../../api/client";
import { useSampleDisplays } from "../../api/samples";
import { ErrorAlert, Loaded, Muted, PageTitle, SectionTitle } from "../../components/common";
import { CheckButton, useConfigEdit } from "../../components/configEdit";
import { FormGrid } from "../../components/FormGrid";
import { compressRuns } from "../../format";

type Row = Schemas["SampleRow"];
const BLANK = {
  key: "",
  name: "",
  space_group: "",
  unit_cell: "",
  pdb: "",
  pdb_in_reduce: true,
  mtz: "",
  pdb_code: "",
  sequence: "",
};
type Values = typeof BLANK;

function valuesOf(row: Row): Values {
  return {
    key: row.key,
    name: row.name,
    space_group: row.space_group,
    unit_cell: row.unit_cell.join(" "),
    pdb: row.pdb ?? "",
    pdb_in_reduce: row.pdb_in_reduce ?? true,
    mtz: row.mtz ?? "",
    pdb_code: row.pdb_code ?? "",
    sequence: row.sequence ?? "",
  };
}

function SampleForm({
  baseHash,
  original,
  initial,
  onSaved,
}: {
  baseHash: string;
  original?: string;
  initial: Values;
  onSaved?: () => void;
}) {
  const [v, setV] = useState(initial);
  const edit = useConfigEdit(() => {
    if (!original) setV(BLANK);
    onSaved?.();
  });
  const field = (key: keyof Values, label: string, extra: object = {}) => (
    <TextField
      label={label}
      value={v[key]}
      onChange={(e) => setV({ ...v, [key]: e.target.value })}
      {...extra}
    />
  );
  return (
    <>
      <FormGrid
        onSubmit={() =>
          edit.check(() =>
            call(
              client.POST("/api/config/samples/preview", {
                body: { ...v, original: original ?? null, base_hash: baseHash },
              }),
            ),
          )
        }
      >
        <ErrorAlert error={edit.error} title="Not saved." />
        {field("key", "Key", {
          required: true,
          placeholder: "cld",
          helperText: `Used in annotations and datasets.${original ? " Can only be renamed while unused." : ""}`,
        })}
        {field("name", "Name", { required: true, placeholder: "Chlorite dismutase" })}
        {field("space_group", "Space group", {
          required: true,
          placeholder: "P212121",
          helperText: "Name or number: 19 is saved as P212121.",
        })}
        {field("unit_cell", "Unit cell", {
          required: true,
          placeholder: "a b c alpha beta gamma",
          helperText: "6 numbers, or 3 for right angles. Checked against the space group.",
        })}
        {field("pdb", "Reference PDB", {
          placeholder: "/path/to/model.pdb",
          helperText: "Used as the reduce reference and for dimple.",
        })}
        <Box>
          <FormControlLabel
            control={
              <Checkbox
                checked={v.pdb_in_reduce}
                onChange={(e) => setV({ ...v, pdb_in_reduce: e.target.checked })}
              />
            }
            label="Use the PDB for reduction"
          />
          <Box sx={{ pl: 3 }}>
            <Muted>
              Off: the PDB is only used for downstream (dimple), not passed to ssx_reduce.
            </Muted>
          </Box>
        </Box>
        {field("mtz", "Reference MTZ")}
        {field("pdb_code", "PDB code")}
        {field("sequence", "Sequence", {
          multiline: true,
          minRows: 2,
          helperText: "One protein sequence in one-letter codes or FASTA.",
        })}
        <Box>
          <CheckButton checking={edit.checking} />
        </Box>
      </FormGrid>
      {edit.dialog}
    </>
  );
}

function DeleteSample({
  baseHash,
  sampleKey,
  label,
}: {
  baseHash: string;
  sampleKey: string;
  label: string;
}) {
  const edit = useConfigEdit();
  return (
    <Box sx={{ mt: 2 }}>
      <ErrorAlert error={edit.error} />
      <Button
        color="error"
        variant="outlined"
        onClick={() =>
          edit.check(() =>
            call(
              client.POST("/api/config/samples/delete/preview", {
                body: { key: sampleKey, base_hash: baseHash },
              }),
            ),
          )
        }
      >
        Delete {label}…
      </Button>
      {edit.dialog}
    </Box>
  );
}

function SampleRows({ row, baseHash }: { row: Row; baseHash: string }) {
  const { samples, sampleLabel } = useSampleDisplays();
  const label = sampleLabel(row.key, row.name);
  const [open, setOpen] = useState(false);
  const used = row.usage.runs.length > 0 || row.usage.datasets.length > 0;
  return (
    <Fragment>
      <TableRow>
        <TableCell>
          <b>{label}</b>
        </TableCell>
        <TableCell>{samples.get(row.key)?.space_group ?? row.space_group}</TableCell>
        <TableCell>{row.unit_cell.join(", ")}</TableCell>
        <TableCell>
          <Muted>
            {row.pdb}
            {row.mtz && (
              <>
                <br />
                {row.mtz}
              </>
            )}
            {!row.pdb_in_reduce && (
              <>
                <br />
                PDB not used for reduction
              </>
            )}
          </Muted>
        </TableCell>
        <TableCell>
          {row.sequence && (
            <Typography
              variant="body2"
              title={row.sequence}
              noWrap
              sx={{ fontFamily: "monospace", maxWidth: "20ch" }}
            >
              {row.sequence}
            </Typography>
          )}
        </TableCell>
        <TableCell>
          {row.usage.runs.length > 0 && `runs ${compressRuns(row.usage.runs)}`}
          {row.usage.runs.length > 0 && row.usage.datasets.length > 0 && "; "}
          {row.usage.datasets.length > 0 && `datasets ${row.usage.datasets.join(", ")}`}
          {!used && <Muted>unused</Muted>}
          {row.problems.map((p) => (
            <Typography key={p} color="error" variant="body2">
              {p}
            </Typography>
          ))}
        </TableCell>
        <TableCell>
          <Button onClick={() => setOpen(!open)}>{open ? "Close" : "Edit"}</Button>
        </TableCell>
      </TableRow>
      <TableRow>
        <TableCell colSpan={7} sx={{ py: 0, borderBottom: open ? undefined : "none" }}>
          <Collapse in={open} unmountOnExit>
            <Box sx={{ py: 2 }}>
              <SampleForm
                baseHash={baseHash}
                original={row.key}
                initial={valuesOf(row)}
                onSaved={() => setOpen(false)}
              />
              {!used && <DeleteSample baseHash={baseHash} sampleKey={row.key} label={label} />}
            </Box>
          </Collapse>
        </TableCell>
      </TableRow>
    </Fragment>
  );
}

export default function Samples() {
  const page = useQuery({
    queryKey: ["config", "samples"],
    queryFn: () => call(client.GET("/api/config/samples")),
  });
  return (
    <>
      <PageTitle sub="Changing a sample's symmetry or reference makes results that used it stale; you'll see how many before saving.">
        Samples
      </PageTitle>
      <Loaded query={page}>
        {(p) => (
          <>
            <Table>
              <TableHead>
                <TableRow>
                  <TableCell>Name</TableCell>
                  <TableCell>Space group</TableCell>
                  <TableCell>Unit cell</TableCell>
                  <TableCell>Reference</TableCell>
                  <TableCell>Sequence</TableCell>
                  <TableCell>Used by</TableCell>
                  <TableCell />
                </TableRow>
              </TableHead>
              <TableBody>
                {p.rows.map((row) => (
                  <SampleRows key={row.key} row={row} baseHash={p.base_hash} />
                ))}
                {!p.rows.length && (
                  <TableRow>
                    <TableCell colSpan={7}>
                      <Muted>No samples yet.</Muted>
                    </TableCell>
                  </TableRow>
                )}
              </TableBody>
            </Table>
            <SectionTitle>Add a sample</SectionTitle>
            <Paper variant="outlined" sx={{ p: 2 }}>
              <SampleForm baseHash={p.base_hash} initial={BLANK} />
            </Paper>
          </>
        )}
      </Loaded>
    </>
  );
}
