import Alert from "@mui/material/Alert";
import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import Checkbox from "@mui/material/Checkbox";
import Collapse from "@mui/material/Collapse";
import FormControlLabel from "@mui/material/FormControlLabel";
import MenuItem from "@mui/material/MenuItem";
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
import { TagsInput } from "../../components/TagsInput";
import { splitList } from "../../format";
import { useDebounced } from "../../useDebounced";

type Page = Schemas["DatasetsPage"];
type Row = Schemas["DatasetRow"];
type Values = {
  name: string;
  sample: string;
  chips: string;
  runs: string;
  tags: string;
  /** For people: shown on the dataset's card */
  note: string;
  primary: boolean;
  space_group: string;
  unit_cell: string;
  kind: Kind;
  /** By stage; empty follows the current approach */
  approaches: Record<string, string>;
};
type Kind = "both" | "diffraction" | "xes";
const BLANK: Values = {
  name: "",
  sample: "",
  chips: "",
  runs: "",
  tags: "",
  note: "",
  primary: false,
  space_group: "",
  unit_cell: "",
  kind: "both",
  // A new dataset follows the current approaches; pick one to pin it
  approaches: {},
};

const KINDS: [Kind, string][] = [
  ["both", "Diffraction and XES"],
  ["diffraction", "Diffraction only"],
  ["xes", "XES only"],
];

/** Whether a dataset of a kind drives a stage (config.DatasetRule.uses). */
// eslint-disable-next-line react-refresh/only-export-components
export function usesStage(kind: Kind, stage: string): boolean {
  if (stage === "xes" || stage === "xes_reduce") return kind !== "diffraction";
  return kind !== "xes";
}

const RULE_FIELDS = ["sample", "chips", "runs", "tags"] as const;

// eslint-disable-next-line react-refresh/only-export-components
export function valuesOf(row: Row): Values {
  const r = row.rule as Record<string, string | (string | number)[] | undefined>;
  const text = (v: string | (string | number)[] | undefined) =>
    Array.isArray(v) ? v.join(", ") : (v ?? "");
  return {
    name: row.name,
    sample: text(r.sample),
    chips: text(r.chips),
    runs: text(r.runs),
    tags: text(r.tags),
    note: text(r.note),
    primary: row.rule.primary === true,
    space_group: text(r.space_group),
    unit_cell: text(r.unit_cell),
    kind: ((row.rule.kind as Kind | undefined) ?? "both") as Kind,
    approaches: { ...((row.rule.approaches as Record<string, string> | undefined) ?? {}) },
  };
}

/** Which runs the rule being typed would match, updated as you type. */
function MatchPreview({ values }: { values: Values }) {
  const rule = useDebounced({
    sample: values.sample,
    chips: values.chips,
    runs: values.runs,
    tags: values.tags,
    kind: values.kind,
    space_group: values.kind === "xes" ? "" : values.space_group,
    unit_cell: values.kind === "xes" ? "" : values.unit_cell,
    approaches:
      values.approaches.integrate && values.kind !== "xes"
        ? { integrate: values.approaches.integrate }
        : undefined,
  });
  const match = useQuery({
    queryKey: ["config", "dataset-match", rule],
    queryFn: () => call(client.POST("/api/config/datasets/match", { body: rule })),
    placeholderData: (previous) => previous,
  });
  const m = match.data;
  if (!m) return null;
  if (m.error) return <Typography color="error">{m.error}</Typography>;
  if (m.everything) return <Muted>Matches every run: add a rule.</Muted>;
  if (!m.match) return null;
  return (
    <>
      {m.reintegration.map((message) => (
        <Alert key={message} severity="warning">
          {message}
        </Alert>
      ))}
      <Muted>
        {m.match.n} runs match ({m.match.n_confirmed} confirmed)
        {m.match.runs && `: ${m.match.runs}`}
      </Muted>
    </>
  );
}

export function DatasetForm({
  page,
  original,
  initial,
  onSaved,
}: {
  page: Page;
  original?: string;
  initial?: Values;
  /** Called with the dataset's name as saved */
  onSaved?: (name: string) => void;
}) {
  const [v, setV] = useState(initial ?? BLANK);
  const { samples } = useSampleDisplays();
  const edit = useConfigEdit(() => {
    if (!original) setV(BLANK);
    onSaved?.(v.name.trim());
  });
  const set =
    (key: Exclude<keyof Values, "approaches" | "kind" | "primary">) =>
    (e: { target: { value: string } }) =>
      setV({ ...v, [key]: e.target.value });
  const setApproach = (stage: string) => (e: { target: { value: string } }) =>
    setV({ ...v, approaches: { ...v.approaches, [stage]: e.target.value } });
  const listId = (name: string) => `${name}-${original ?? "new"}`;
  return (
    <>
      <FormGrid
        onSubmit={() =>
          edit.check(() =>
            call(
              client.POST("/api/config/datasets/preview", {
                body: {
                  ...v,
                  space_group: v.kind === "xes" ? "" : v.space_group,
                  unit_cell: v.kind === "xes" ? "" : v.unit_cell,
                  // Only the stages of its kind have an approach
                  approaches: Object.fromEntries(
                    Object.entries(v.approaches).filter(([s]) => usesStage(v.kind, s)),
                  ),
                  original: original ?? null,
                  base_hash: page.base_hash,
                },
              }),
            ),
          )
        }
      >
        <ErrorAlert error={edit.error} title="Not saved." />
        <TextField
          label="Name"
          required
          placeholder="cld_nascn"
          value={v.name}
          onChange={set("name")}
        />
        <TextField select label="Sample" value={v.sample} onChange={set("sample")}>
          <MenuItem value="">
            <em>(any)</em>
          </MenuItem>
          {[...samples].map(([key, sample]) => (
            <MenuItem key={key} value={key}>
              {sample.label}
            </MenuItem>
          ))}
        </TextField>
        <TextField
          label="Chips"
          placeholder="comma-separated"
          value={v.chips}
          onChange={set("chips")}
          slotProps={{ htmlInput: { list: listId("chips") } }}
        />
        <datalist id={listId("chips")}>
          {page.known.chips.map((c) => (
            <option key={c} value={c} />
          ))}
        </datalist>
        <TextField
          label="Runs"
          placeholder="e.g. 2362-2387, 2400-"
          value={v.runs}
          onChange={set("runs")}
        />
        <TagsInput
          value={splitList(v.tags)}
          onChange={(tags) => setV({ ...v, tags: tags.join(", ") })}
          options={page.known.tags}
          placeholder="Enter to add"
          helperText="Runs must have exactly these tags. Leave blank for any tags."
        />
        <FormControlLabel
          label="Primary Target"
          control={
            <Checkbox
              checked={v.primary}
              onChange={(e) => setV({ ...v, primary: e.target.checked })}
            />
          }
        />
        <TextField
          label="Note"
          multiline
          placeholder="For people: shown on the dataset's card"
          value={v.note}
          onChange={set("note")}
        />
        <TextField
          select
          label="Reduced for"
          value={v.kind}
          onChange={(e) => setV({ ...v, kind: e.target.value as Kind })}
          helperText={
            v.kind === "both"
              ? undefined
              : `No ${v.kind === "xes" ? "Rayonix" : "XES"} reduce, and its runs' ${v.kind === "xes" ? "integrate" : "XES"} approach isn't set by this dataset`
          }
        >
          {KINDS.map(([k, label]) => (
            <MenuItem key={k} value={k}>
              {label}
            </MenuItem>
          ))}
        </TextField>
        {v.kind !== "xes" && (
          <>
            <TextField
              label="Space group override"
              placeholder="e.g. P212121"
              value={v.space_group}
              onChange={set("space_group")}
              helperText="Leave blank to use the sample’s space group."
            />
            <TextField
              label="Unit cell override"
              placeholder="a, b, c, α, β, γ"
              value={v.unit_cell}
              onChange={set("unit_cell")}
              helperText="Leave blank to use the sample’s cell. A change to the indexing cell requires reintegration."
            />
          </>
        )}
        {page.stages
          .filter((c) => usesStage(v.kind, c.stage))
          .map((c) => (
            <TextField
              key={c.stage}
              select
              label={`${c.label} approach`}
              value={v.approaches[c.stage] ?? ""}
              onChange={setApproach(c.stage)}
              helperText={
                c.stage === "integrate" || c.stage === "xes"
                  ? "Its runs are processed with this as well as any other approach they need"
                  : undefined
              }
            >
              <MenuItem value="">
                <em>(follow current: {c.current})</em>
              </MenuItem>
              {v.approaches[c.stage] && !c.available.includes(v.approaches[c.stage]) && (
                <MenuItem value={v.approaches[c.stage]} disabled>
                  {v.approaches[c.stage]} (retired)
                </MenuItem>
              )}
              {c.available.map((a) => (
                <MenuItem key={a} value={a}>
                  {a}
                </MenuItem>
              ))}
            </TextField>
          ))}
        <MatchPreview values={v} />
        <Box>
          <CheckButton checking={edit.checking} />
        </Box>
      </FormGrid>
      {edit.dialog}
    </>
  );
}

function DeleteDataset({ baseHash, name }: { baseHash: string; name: string }) {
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
              client.POST("/api/config/datasets/delete/preview", {
                body: { key: name, base_hash: baseHash },
              }),
            ),
          )
        }
      >
        Delete {name}…
      </Button>
      {edit.dialog}
    </Box>
  );
}

function DatasetRows({ row, page }: { row: Row; page: Page }) {
  const { sampleLabel } = useSampleDisplays();
  const [open, setOpen] = useState(false);
  const rule = row.rule as Record<string, unknown>;
  return (
    <Fragment>
      <TableRow>
        <TableCell>
          <b>{row.name}</b>
          {rule.primary === true && <Typography variant="body2">Primary Target</Typography>}
          {rule.kind != null && rule.kind !== "both" && (
            <Typography variant="body2">
              {KINDS.find(([k]) => k === rule.kind)?.[1] ?? String(rule.kind)}
            </Typography>
          )}
          {Object.entries((rule.approaches as Record<string, string> | undefined) ?? {}).map(
            ([stage, approach]) => (
              <Typography key={stage} variant="body2" color="text.secondary">
                {stage.replace("_", " ")}: {approach}
              </Typography>
            ),
          )}
        </TableCell>
        <TableCell>
          {RULE_FIELDS.filter((f) => rule[f] != null).map((f) => (
            <div key={f}>
              <Muted>{f}</Muted>{" "}
              {f === "sample" && typeof rule.sample === "string"
                ? sampleLabel(rule.sample)
                : Array.isArray(rule[f])
                  ? (rule[f] as string[]).join(", ")
                  : String(rule[f])}
            </div>
          ))}
        </TableCell>
        <TableCell>
          {row.match.n_confirmed} confirmed{row.match.runs && `: ${row.match.runs}`}
          {row.match.unconfirmed && (
            <Typography variant="body2" color="text.secondary">
              not confirmed: {row.match.unconfirmed}
            </Typography>
          )}
        </TableCell>
        <TableCell>
          <Button onClick={() => setOpen(!open)}>{open ? "Close" : "Edit"}</Button>
        </TableCell>
      </TableRow>
      <TableRow>
        <TableCell colSpan={4} sx={{ py: 0, borderBottom: open ? undefined : "none" }}>
          <Collapse in={open} unmountOnExit>
            <Box sx={{ py: 2 }}>
              <DatasetForm
                page={page}
                original={row.name}
                initial={valuesOf(row)}
                onSaved={() => setOpen(false)}
              />
              <DeleteDataset baseHash={page.base_hash} name={row.name} />
            </Box>
          </Collapse>
        </TableCell>
      </TableRow>
    </Fragment>
  );
}

export default function ConfigDatasets() {
  const page = useQuery({
    queryKey: ["config", "datasets"],
    queryFn: () => call(client.GET("/api/config/datasets")),
  });
  return (
    <>
      <PageTitle sub="A dataset is a rule over run annotations: every confirmed run matching all of its fields is reduced together, once they are all integrated. Leave a field empty to not filter on it.">
        Datasets
      </PageTitle>
      <Loaded query={page}>
        {(p) => (
          <>
            <Table>
              <TableHead>
                <TableRow>
                  <TableCell>Name</TableCell>
                  <TableCell>Rule</TableCell>
                  <TableCell>Matches</TableCell>
                  <TableCell />
                </TableRow>
              </TableHead>
              <TableBody>
                {p.rows.map((row) => (
                  <DatasetRows key={row.name} row={row} page={p} />
                ))}
                {!p.rows.length && (
                  <TableRow>
                    <TableCell colSpan={4}>
                      <Muted>No datasets yet.</Muted>
                    </TableCell>
                  </TableRow>
                )}
              </TableBody>
            </Table>
            <SectionTitle>Add a dataset</SectionTitle>
            <Paper variant="outlined" sx={{ p: 2 }}>
              <DatasetForm page={p} />
            </Paper>
          </>
        )}
      </Loaded>
    </>
  );
}
