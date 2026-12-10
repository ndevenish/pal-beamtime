import Alert from "@mui/material/Alert";
import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import Checkbox from "@mui/material/Checkbox";
import Collapse from "@mui/material/Collapse";
import FormControlLabel from "@mui/material/FormControlLabel";
import MenuItem from "@mui/material/MenuItem";
import Paper from "@mui/material/Paper";
import Tab from "@mui/material/Tab";
import Tabs from "@mui/material/Tabs";
import Table from "@mui/material/Table";
import TableBody from "@mui/material/TableBody";
import TableCell from "@mui/material/TableCell";
import TableHead from "@mui/material/TableHead";
import TableRow from "@mui/material/TableRow";
import TextField from "@mui/material/TextField";
import Typography from "@mui/material/Typography";
import { useQuery } from "@tanstack/react-query";
import { Fragment, useState } from "react";
import { useSearchParams } from "react-router";
import { call, client, type Schemas } from "../../api/client";
import {
  DatasetLinks,
  ErrorAlert,
  Loaded,
  Mono,
  Muted,
  PageTitle,
  SectionTitle,
  StateChip,
} from "../../components/common";
import { CheckButton, useConfigEdit } from "../../components/configEdit";
import { FormGrid } from "../../components/FormGrid";
import { NoteEditor } from "../../components/NoteEditor";

type Stage = Schemas["StageApproachesOut"];
type Item = Schemas["ApproachRow"];

const PLACEHOLDERS: Record<string, string> = {
  integrate: "extra_args: [min_spot_size=3]",
  reduce: "nproc: 16",
  downstream: "extra_args: [--free-r-flags, free.mtz]",
};

function CurrentForm({ stage, baseHash }: { stage: Stage; baseHash: string }) {
  const [name, setName] = useState(stage.current);
  const edit = useConfigEdit();
  return (
    <>
      <Box
        component="form"
        onSubmit={(e) => {
          e.preventDefault();
          edit.check(() =>
            call(
              client.POST("/api/config/approaches/current/preview", {
                body: { base_hash: baseHash, stage: stage.stage, name },
              }),
            ),
          );
        }}
        sx={{ display: "flex", gap: 1, alignItems: "center", mb: 1.5 }}
      >
        <TextField
          select
          label="Current approach"
          value={name}
          onChange={(e) => setName(e.target.value)}
          sx={{ minWidth: 220 }}
        >
          {stage.items
            .filter((it) => !it.retired || it.name === stage.current)
            .map((it) => (
              <MenuItem key={it.name} value={it.name} disabled={it.retired}>
                {it.name}
                {it.retired ? " (retired)" : ""}
              </MenuItem>
            ))}
        </TextField>
        <CheckButton checking={edit.checking} disabled={name === stage.current} />
      </Box>
      <ErrorAlert error={edit.error} />
      {edit.dialog}
    </>
  );
}

interface Values {
  name: string;
  note: string;
  extends: string;
  params: string;
  series_repeat: string;
  group_labels: string;
  make_current: boolean;
}

function ApproachForm({
  stage,
  baseHash,
  item,
  onSaved,
}: {
  stage: Stage;
  baseHash: string;
  item?: Item; // editing this one, or a new approach
  onSaved?: () => void;
}) {
  const initial: Values = item
    ? {
        name: item.name,
        note: item.note ?? "",
        extends: item.extends ?? "",
        params: item.own_params_yaml,
        series_repeat: item.series_repeat != null ? String(item.series_repeat) : "",
        group_labels: (item.group_labels ?? []).join(", "),
        make_current: false,
      }
    : {
        name: "",
        note: "",
        extends:
          stage.items.find((it) => it.name === stage.current && !it.retired)?.name ??
          stage.items.find((it) => !it.retired)?.name ??
          "",
        params: "",
        series_repeat: "",
        group_labels: "",
        make_current: false,
      };
  const [v, setV] = useState(initial);
  const edit = useConfigEdit(() => {
    if (!item) setV(initial);
    onSaved?.();
  });
  const set = (key: keyof Values) => (e: { target: { value: string } }) =>
    setV({ ...v, [key]: e.target.value });
  const ownScript = item?.own_script ?? false;
  return (
    <>
      <FormGrid
        onSubmit={() =>
          edit.check(() =>
            call(
              client.POST("/api/config/approaches/preview", {
                body: {
                  base_hash: baseHash,
                  stage: stage.stage,
                  original: item?.name ?? null,
                  name: v.name,
                  note: v.note,
                  params: v.params,
                  series_repeat: v.series_repeat,
                  group_labels: v.group_labels,
                  make_current: v.make_current,
                  // Omitted for an approach with its own script, so it keeps it
                  ...(ownScript ? {} : { extends: v.extends || null }),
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
          value={v.name}
          onChange={set("name")}
          placeholder="e.g. tuned-v2"
          helperText={
            item
              ? undefined
              : "Include a version: names are how results are traced back to settings."
          }
        />
        <TextField
          label="Note"
          multiline
          minRows={2}
          value={v.note}
          onChange={set("note")}
          placeholder="What it's for, e.g. refine the detector per run: the distance changes chip to chip"
          helperText="For people: changes no results"
        />
        {ownScript ? (
          <Muted>This approach has its own script: edit that in the Raw YAML page.</Muted>
        ) : (
          <TextField select label="Extends" value={v.extends} onChange={set("extends")}>
            {stage.items
              .filter(
                (other) =>
                  (other.name !== item?.name && !other.retired) || other.name === item?.extends,
              )
              .map((other) => (
                <MenuItem key={other.name} value={other.name} disabled={other.retired}>
                  {other.name}
                  {other.retired ? " (retired)" : ""}
                </MenuItem>
              ))}
          </TextField>
        )}
        <TextField
          label="Params (YAML)"
          multiline
          minRows={3}
          value={v.params}
          onChange={set("params")}
          placeholder={PLACEHOLDERS[stage.stage]}
          helperText={
            ownScript
              ? undefined
              : "Merged over the params of the approach it extends: a list (e.g. extra_args) adds to its list, a table is merged key by key, anything else replaces its value."
          }
          slotProps={{ htmlInput: { style: { fontFamily: "monospace", fontSize: 12 } } }}
        />
        {stage.stage === "reduce" && (
          <>
            <TextField
              label="Series repeat"
              value={v.series_repeat}
              onChange={set("series_repeat")}
              placeholder="inherited"
            />
            <TextField
              label="Group labels"
              value={v.group_labels}
              onChange={set("group_labels")}
              placeholder="e.g. odd, even"
            />
          </>
        )}
        {!item && (
          <FormControlLabel
            control={
              <Checkbox
                checked={v.make_current}
                onChange={(e) => setV({ ...v, make_current: e.target.checked })}
              />
            }
            label="Make current"
          />
        )}
        {item && item.usage.jobs > 0 && (
          <Alert severity="warning">
            This approach has {item.usage.jobs} jobs: editing it makes their results stale. A new
            approach is usually better.
          </Alert>
        )}
        <Box>
          <CheckButton checking={edit.checking} />
        </Box>
      </FormGrid>
      {edit.dialog}
    </>
  );
}

function DeleteApproach({
  stage,
  name,
  baseHash,
}: {
  stage: string;
  name: string;
  baseHash: string;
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
              client.POST("/api/config/approaches/delete/preview", {
                body: { base_hash: baseHash, stage, name },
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

// The menu entry that clears the datasets' choice: they follow the current one
const DEFAULT = "(default)";

/** Point every dataset that uses this approach at another one. */
function MoveDatasets({ stage, item, baseHash }: { stage: Stage; item: Item; baseHash: string }) {
  const edit = useConfigEdit();
  return (
    <>
      <TextField
        select
        size="small"
        label="Move all to…"
        value=""
        disabled={edit.checking}
        onChange={(e) => {
          const to = e.target.value === DEFAULT ? null : e.target.value;
          edit.check(() =>
            call(
              client.POST("/api/config/approaches/move/preview", {
                body: { base_hash: baseHash, stage: stage.stage, name: item.name, to },
              }),
            ),
          );
        }}
        sx={{ mt: 1, minWidth: 200 }}
      >
        <MenuItem value={DEFAULT}>(Default)</MenuItem>
        {stage.items
          .filter((it) => it.name !== item.name && !it.retired)
          .map((it) => (
            <MenuItem key={it.name} value={it.name}>
              {it.name}
            </MenuItem>
          ))}
      </TextField>
      <ErrorAlert error={edit.error} />
      {edit.dialog}
    </>
  );
}

function RetirementAction({
  stage,
  item,
  baseHash,
}: {
  stage: Stage;
  item: Item;
  baseHash: string;
}) {
  const edit = useConfigEdit();
  return (
    <>
      <Button
        disabled={edit.checking}
        onClick={() =>
          edit.check(() =>
            call(
              client.POST("/api/config/approaches/retire/preview", {
                body: {
                  base_hash: baseHash,
                  stage: stage.stage,
                  name: item.name,
                  retired: !item.retired,
                },
              }),
            ),
          )
        }
      >
        {item.retired ? "Restore…" : "Retire…"}
      </Button>
      <ErrorAlert error={edit.error} />
      {edit.dialog}
    </>
  );
}

function ApproachRows({ stage, item, baseHash }: { stage: Stage; item: Item; baseHash: string }) {
  const [open, setOpen] = useState(false);
  const origin =
    item.builtin && !item.in_file
      ? "built in"
      : item.extends
        ? `extends ${item.extends}`
        : "own script";
  return (
    <Fragment>
      <TableRow>
        <TableCell>
          <b>{item.name}</b> {item.name === stage.current && <StateChip state="current" />}
          {item.retired && <StateChip state="retired" label="Retired" />}
          <Typography variant="body2" color="text.secondary">
            {origin} · {item.fingerprint}
          </Typography>
          <Box sx={{ mt: 0.5, maxWidth: 420 }}>
            {item.in_file ? (
              <NoteEditor
                dense
                note={item.note ?? ""}
                save={(note, who) =>
                  call(
                    client.POST("/api/config/approaches/note", {
                      body: { stage: stage.stage, name: item.name, note, who },
                    }),
                  )
                }
                helperText="What this approach is for; saved straight away, changes no results"
              />
            ) : (
              item.note && (
                <Typography variant="body2" sx={{ fontStyle: "italic", whiteSpace: "pre-line" }}>
                  {item.note}
                </Typography>
              )
            )}
          </Box>
        </TableCell>
        <TableCell sx={{ maxWidth: 560 }}>
          {item.series_repeat != null && (
            <div>
              series_repeat {item.series_repeat}
              {item.group_labels && ` (${item.group_labels.join(", ")})`}
            </div>
          )}
          {item.requires_pdb && (
            <div>
              <Muted>needs a reference PDB</Muted>
            </div>
          )}
          {item.params_yaml ? <Mono>{item.params_yaml}</Mono> : <Muted>no params</Muted>}
          {item.script && (
            <details>
              <summary>
                <Muted>script</Muted>
              </summary>
              <Mono>{item.script}</Mono>
            </details>
          )}
        </TableCell>
        <TableCell>
          {item.usage.jobs} jobs
          {item.usage.extends.length > 0 && (
            <Typography variant="body2" color="text.secondary">
              Extended by {item.usage.extends.join(", ")}
            </Typography>
          )}
          {item.usage.datasets.length > 0 && (
            <>
              <Typography variant="body2" color="text.secondary">
                datasets: <DatasetLinks names={item.usage.datasets} />
              </Typography>
              <MoveDatasets stage={stage} item={item} baseHash={baseHash} />
            </>
          )}
        </TableCell>
        <TableCell>
          <RetirementAction stage={stage} item={item} baseHash={baseHash} />
          {item.in_file && (
            <Button onClick={() => setOpen(!open)}>{open ? "Close" : "Edit"}</Button>
          )}
        </TableCell>
      </TableRow>
      {item.in_file && (
        <TableRow>
          <TableCell colSpan={4} sx={{ py: 0, borderBottom: open ? undefined : "none" }}>
            <Collapse in={open} unmountOnExit>
              <Box sx={{ py: 2 }}>
                <ApproachForm
                  stage={stage}
                  baseHash={baseHash}
                  item={item}
                  onSaved={() => setOpen(false)}
                />
                {!item.builtin && (
                  <DeleteApproach stage={stage.stage} name={item.name} baseHash={baseHash} />
                )}
              </Box>
            </Collapse>
          </TableCell>
        </TableRow>
      )}
    </Fragment>
  );
}

function StageSection({ stage, baseHash }: { stage: Stage; baseHash: string }) {
  const [adding, setAdding] = useState(false);
  return (
    <>
      <SectionTitle>{stage.stage[0].toUpperCase() + stage.stage.slice(1)}</SectionTitle>
      <CurrentForm key={baseHash} stage={stage} baseHash={baseHash} />
      <Table>
        <TableHead>
          <TableRow>
            <TableCell>Name</TableCell>
            <TableCell>Settings</TableCell>
            <TableCell>Results</TableCell>
            <TableCell />
          </TableRow>
        </TableHead>
        <TableBody>
          {stage.items.map((item) => (
            <ApproachRows key={item.name} stage={stage} item={item} baseHash={baseHash} />
          ))}
        </TableBody>
      </Table>
      <Button sx={{ mt: 1 }} onClick={() => setAdding(!adding)}>
        {adding ? "Close" : `New ${stage.stage} approach…`}
      </Button>
      <Collapse in={adding} unmountOnExit>
        <Paper variant="outlined" sx={{ p: 2, mt: 1 }}>
          <ApproachForm stage={stage} baseHash={baseHash} onSaved={() => setAdding(false)} />
        </Paper>
      </Collapse>
    </>
  );
}

/** A readable label for a stage, for the tab: "xes_reduce" → "Xes Reduce". */
function stageLabel(stage: string) {
  return stage
    .split("_")
    .map((word) => word[0].toUpperCase() + word.slice(1))
    .join(" ");
}

export default function Approaches() {
  const page = useQuery({
    queryKey: ["config", "approaches"],
    queryFn: () => call(client.GET("/api/config/approaches")),
  });
  // The selected stage lives in the URL so the back button restores it.
  const [params, setParams] = useSearchParams();
  const selectStage = (stage: string, defaultStage: string) => {
    const next = new URLSearchParams(params);
    if (stage === defaultStage) next.delete("stage");
    else next.set("stage", stage);
    setParams(next, { replace: true });
  };
  return (
    <>
      <PageTitle sub="An approach is a named recipe for one stage. Changing an approach, or which one is current, makes the results it affects stale: you'll see how many before saving. To try a variation, make a new approach that extends an existing one with different parameters, rather than editing one that already has results.">
        Approaches
      </PageTitle>
      <Loaded query={page}>
        {(p) => {
          const requested = params.get("stage");
          const found = requested ? p.stages.findIndex((s) => s.stage === requested) : -1;
          const active = found >= 0 ? found : 0;
          return (
            <>
              <Tabs
                value={active}
                onChange={(_, value) => selectStage(p.stages[value].stage, p.stages[0].stage)}
                variant="scrollable"
                allowScrollButtonsMobile
                sx={{ borderBottom: 1, borderColor: "divider", mb: 2 }}
              >
                {p.stages.map((s, i) => (
                  <Tab key={s.stage} value={i} label={stageLabel(s.stage)} />
                ))}
              </Tabs>
              <StageSection stage={p.stages[active]} baseHash={p.base_hash} />
            </>
          );
        }}
      </Loaded>
    </>
  );
}
