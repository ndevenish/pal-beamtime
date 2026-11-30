import Alert from "@mui/material/Alert";
import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import Checkbox from "@mui/material/Checkbox";
import Chip from "@mui/material/Chip";
import Collapse from "@mui/material/Collapse";
import FormControlLabel from "@mui/material/FormControlLabel";
import MenuItem from "@mui/material/MenuItem";
import Paper from "@mui/material/Paper";
import Tab from "@mui/material/Tab";
import Tabs from "@mui/material/Tabs";
import TextField from "@mui/material/TextField";
import Typography from "@mui/material/Typography";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { call, client, type Schemas } from "../../api/client";
import {
  DatasetLinks,
  ErrorAlert,
  Loaded,
  Mono,
  Muted,
  PageTitle,
  StateChip,
} from "../../components/common";
import { CheckButton, useConfigEdit } from "../../components/configEdit";
import { FormGrid } from "../../components/FormGrid";
import { NoteEditor } from "../../components/NoteEditor";

type Stage = Schemas["StageApproachesOut"];
type Item = Schemas["ApproachRow"];
type Page = Schemas["ApproachesPage"];

const PLACEHOLDERS: Record<string, string> = {
  integrate: "extra_args: [min_spot_size=3]",
  reduce: "nproc: 16",
  downstream: "extra_args: [--free-r-flags, free.mtz]",
};

/** The special tab key that shows the "new approach" form. */
const NEW_TAB = "__new__";

function MakeCurrent({ stage, baseHash, name }: { stage: Stage; baseHash: string; name: string }) {
  const edit = useConfigEdit();
  return (
    <>
      <Button
        variant="contained"
        disabled={edit.checking}
        onClick={() =>
          edit.check(() =>
            call(
              client.POST("/api/config/approaches/current/preview", {
                body: { base_hash: baseHash, stage: stage.stage, name },
              }),
            ),
          )
        }
      >
        Set as current
      </Button>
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
        params: item.params_yaml,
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
          helperText={item ? undefined : "Merged over the params of the approach it extends."}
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

function ApproachPanel({ stage, item, baseHash }: { stage: Stage; item: Item; baseHash: string }) {
  const [open, setOpen] = useState(false);
  const origin =
    item.builtin && !item.in_file
      ? "built in"
      : item.extends
        ? `extends ${item.extends}`
        : "own script";
  const isCurrent = item.name === stage.current;
  return (
    <>
      <Box
        sx={{
          display: "flex",
          gap: 1,
          alignItems: "center",
          flexWrap: "wrap",
          rowGap: 0.5,
          mb: 0.5,
        }}
      >
        <Typography variant="h2" sx={{ my: 0 }}>
          {item.name}
        </Typography>
        <Chip size="small" variant="outlined" label={stage.stage} />
        {isCurrent && <StateChip state="current" />}
        {item.retired && <StateChip state="retired" label="Retired" />}
      </Box>

      {item.in_file ? (
        <Box sx={{ maxWidth: 560, mb: 1 }}>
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
        </Box>
      ) : (
        item.note && (
          <Typography variant="body2" sx={{ fontStyle: "italic", mb: 1, whiteSpace: "pre-line" }}>
            {item.note}
          </Typography>
        )
      )}

      <Box sx={{ display: "flex", gap: 4, flexWrap: "wrap", rowGap: 1 }}>
        <Box sx={{ minWidth: 280 }}>
          <Typography variant="body2" color="text.secondary">
            {origin} · {item.fingerprint}
          </Typography>
          {item.series_repeat != null && (
            <div>
              series_repeat {item.series_repeat}
              {item.group_labels && ` (${item.group_labels.join(", ")})`}
            </div>
          )}
          {item.requires_pdb && <Muted>needs a reference PDB</Muted>}
          <Box sx={{ mt: 1, maxWidth: 560 }}>
            {item.params_yaml ? <Mono>{item.params_yaml}</Mono> : <Muted>no params</Muted>}
            {item.script && (
              <details>
                <summary>
                  <Muted>script</Muted>
                </summary>
                <Mono>{item.script}</Mono>
              </details>
            )}
          </Box>
        </Box>
        <Box sx={{ minWidth: 240 }}>
          <div>
            <b>{item.usage.jobs}</b> jobs
          </div>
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
        </Box>
      </Box>

      <Box sx={{ mt: 2, display: "flex", gap: 1, flexWrap: "wrap", alignItems: "center" }}>
        {!isCurrent && !item.retired && (
          <MakeCurrent stage={stage} baseHash={baseHash} name={item.name} />
        )}
        <RetirementAction stage={stage} item={item} baseHash={baseHash} />
        {item.in_file && <Button onClick={() => setOpen(!open)}>{open ? "Close" : "Edit"}</Button>}
      </Box>

      {item.in_file && (
        <Collapse in={open} unmountOnExit>
          <Paper variant="outlined" sx={{ p: 2, mt: 2 }}>
            <ApproachForm
              stage={stage}
              baseHash={baseHash}
              item={item}
              onSaved={() => setOpen(false)}
            />
            {!item.builtin && (
              <DeleteApproach stage={stage.stage} name={item.name} baseHash={baseHash} />
            )}
          </Paper>
        </Collapse>
      )}
    </>
  );
}

function NewApproachPanel({ p, baseHash }: { p: Page; baseHash: string }) {
  const [stageName, setStageName] = useState(p.stages[0].stage);
  const stage = p.stages.find((s) => s.stage === stageName) ?? p.stages[0];
  return (
    <>
      <Typography variant="h2" sx={{ my: 1 }}>
        New approach
      </Typography>
      <Box sx={{ display: "flex", gap: 1, alignItems: "center", mb: 2 }}>
        <TextField
          select
          label="Stage"
          value={stageName}
          onChange={(e) => setStageName(e.target.value)}
          sx={{ minWidth: 220 }}
        >
          {p.stages.map((s) => (
            <MenuItem key={s.stage} value={s.stage}>
              {s.stage[0].toUpperCase() + s.stage.slice(1)}
            </MenuItem>
          ))}
        </TextField>
      </Box>
      <Paper variant="outlined" sx={{ p: 2 }}>
        <ApproachForm key={stageName} stage={stage} baseHash={baseHash} />
      </Paper>
    </>
  );
}

export default function Approaches() {
  const page = useQuery({
    queryKey: ["config", "approaches"],
    queryFn: () => call(client.GET("/api/config/approaches")),
  });
  const [sel, setSel] = useState("");
  return (
    <>
      <PageTitle sub="An approach is a named recipe for one stage. Changing an approach, or which one is current, makes the results it affects stale: you'll see how many before saving. To try a variation, make a new approach that extends an existing one with different parameters, rather than editing one that already has results.">
        Approaches
      </PageTitle>
      <Loaded query={page}>
        {(p) => {
          const flat = p.stages.flatMap((stage) =>
            stage.items.map((item) => ({ stage, item, key: stage.stage + ":" + item.name })),
          );
          const keys = [...flat.map((f) => f.key), NEW_TAB];
          const active = sel && keys.includes(sel) ? sel : (flat[0]?.key ?? NEW_TAB);
          const found = flat.find((f) => f.key === active);
          return (
            <>
              <Tabs
                value={active}
                onChange={(_, value) => setSel(value)}
                variant="scrollable"
                allowScrollButtonsMobile
                sx={{ borderBottom: 1, borderColor: "divider", mb: 2 }}
              >
                {flat.map((f) => (
                  <Tab
                    key={f.key}
                    value={f.key}
                    label={
                      <span>
                        {f.item.name === f.stage.current && (
                          <Box component="span" aria-label="current" sx={{ color: "success.main" }}>
                            {"● "}
                          </Box>
                        )}
                        {f.stage.stage}: {f.item.name}
                      </span>
                    }
                  />
                ))}
                <Tab key={NEW_TAB} value={NEW_TAB} label="New approach" />
              </Tabs>
              {found ? (
                <ApproachPanel stage={found.stage} item={found.item} baseHash={p.base_hash} />
              ) : (
                <NewApproachPanel p={p} baseHash={p.base_hash} />
              )}
            </>
          );
        }}
      </Loaded>
    </>
  );
}
