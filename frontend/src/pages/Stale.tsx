import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import Checkbox from "@mui/material/Checkbox";
import IconButton from "@mui/material/IconButton";
import Paper from "@mui/material/Paper";
import Table from "@mui/material/Table";
import TableBody from "@mui/material/TableBody";
import TableCell from "@mui/material/TableCell";
import TableHead from "@mui/material/TableHead";
import TableRow from "@mui/material/TableRow";
import Typography from "@mui/material/Typography";
import ChevronRightIcon from "@mui/icons-material/ChevronRight";
import ExpandMoreIcon from "@mui/icons-material/ExpandMore";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { call, client, type Schemas, type TargetState } from "../api/client";
import {
  ErrorAlert,
  Loaded,
  Muted,
  PageTitle,
  SectionTitle,
  TargetLink,
} from "../components/common";
import { useQueue } from "../components/useQueue";
import { plural } from "../format";

const STAGES = ["integrate", "reduce", "downstream", "xes", "xes_reduce"] as const;

type Group = Schemas["RunGroupOut"];

const runOf = (target: string) =>
  target.startsWith("run:") ? Number(target.slice(4).split("@")[0]) : null;

function groupLabel(g: Group) {
  const what = g.chip ? `chip ${g.chip}` : (g.sample ?? g.tags.join(", "));
  return `Runs ${g.first === g.last ? g.first : `${g.first}–${g.last}`}${what ? ` · ${what}` : ""}`;
}

/** Targets in display order, the per-run ones gathered by their run group. */
function sections(items: TargetState[], groups: Group[]) {
  const out: { group: Group | null; items: TargetState[] }[] = [];
  for (const item of items) {
    const run = runOf(item.target);
    const group =
      run == null ? null : (groups.find((g) => g.first <= run && run <= g.last) ?? null);
    const last = out[out.length - 1];
    if (group && last?.group === group) last.items.push(item);
    else out.push({ group, items: [item] });
  }
  return out;
}

function StageTable({
  stage,
  items,
  groups,
  onReprocess,
  busy,
}: {
  stage: string;
  items: TargetState[];
  groups: Group[];
  onReprocess: (targets: string[]) => void;
  busy: boolean;
}) {
  const [unticked, setUnticked] = useState<Set<string>>(new Set());
  const [open, setOpen] = useState<Set<number>>(new Set());
  const all = items.map((s) => s.target);
  const selected = all.filter((t) => !unticked.has(t));
  const setTicked = (targets: string[], ticked: boolean) =>
    setUnticked((u) => {
      const next = new Set(u);
      for (const t of targets) {
        if (ticked) next.delete(t);
        else next.add(t);
      }
      return next;
    });
  const row = (s: TargetState, indent = false) => (
    <TableRow key={s.target} hover>
      <TableCell padding="checkbox" sx={indent ? { pl: 4 } : undefined}>
        <Checkbox
          checked={!unticked.has(s.target)}
          onChange={(e) => setTicked([s.target], e.target.checked)}
        />
      </TableCell>
      <TableCell sx={indent ? { pl: 4 } : undefined}>
        <TargetLink target={s.target} />
      </TableCell>
      <TableCell>{s.detail}</TableCell>
      <TableCell>
        {s.latest_job && `${s.latest_job.id} · ${s.latest_job.approach} · ${s.latest_job.state}`}
      </TableCell>
    </TableRow>
  );
  return (
    <>
      <SectionTitle>
        {stage[0].toUpperCase() + stage.slice(1)} ({items.length})
      </SectionTitle>
      {items.length ? (
        <>
          <Button
            variant="contained"
            disabled={!selected.length || busy}
            onClick={() => onReprocess(selected)}
            sx={{ mb: 1 }}
          >
            Reprocess {plural(selected.length, "target")}
          </Button>
          <Table>
            <TableHead>
              <TableRow>
                <TableCell padding="checkbox">
                  <Checkbox
                    checked={selected.length === all.length}
                    indeterminate={!!selected.length && selected.length < all.length}
                    onChange={(e) => setUnticked(e.target.checked ? new Set() : new Set(all))}
                  />
                </TableCell>
                <TableCell>Target</TableCell>
                <TableCell>Why</TableCell>
                <TableCell>Last job</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {sections(items, groups).map(({ group, items: members }) => {
                if (!group || members.length === 1) return members.map((m) => row(m));
                const targets = members.map((m) => m.target);
                const ticked = targets.filter((t) => !unticked.has(t)).length;
                const expanded = open.has(group.first);
                const reasons = [...new Set(members.map((m) => m.detail))];
                return [
                  <TableRow key={`group-${group.first}`} hover sx={{ bgcolor: "action.hover" }}>
                    <TableCell padding="checkbox">
                      <Checkbox
                        checked={ticked === targets.length}
                        indeterminate={ticked > 0 && ticked < targets.length}
                        onChange={(e) => setTicked(targets, e.target.checked)}
                      />
                    </TableCell>
                    <TableCell>
                      <IconButton
                        size="small"
                        aria-label={expanded ? "Hide runs" : "Show runs"}
                        onClick={() =>
                          setOpen((o) => {
                            const next = new Set(o);
                            if (next.has(group.first)) next.delete(group.first);
                            else next.add(group.first);
                            return next;
                          })
                        }
                      >
                        {expanded ? (
                          <ExpandMoreIcon fontSize="small" />
                        ) : (
                          <ChevronRightIcon fontSize="small" />
                        )}
                      </IconButton>
                      {groupLabel(group)} <Muted>({plural(members.length, "run")})</Muted>
                    </TableCell>
                    <TableCell>
                      {reasons.length === 1 ? reasons[0] : <Muted>various</Muted>}
                    </TableCell>
                    <TableCell />
                  </TableRow>,
                  ...(expanded ? members.map((m) => row(m, true)) : []),
                ];
              })}
            </TableBody>
          </Table>
        </>
      ) : (
        <Muted>Nothing stale.</Muted>
      )}
    </>
  );
}

export default function Stale() {
  const stale = useQuery({
    queryKey: ["stale"],
    queryFn: () => call(client.GET("/api/stale")),
    refetchInterval: 15000,
  });
  const { queue, pending, error, dialog } = useQueue();
  return (
    <Loaded query={stale}>
      {(s) => (
        <>
          <PageTitle
            sub={`A result is stale when its approach is no longer current or its inputs changed (sample, geometry, mask, data files, upstream results). Reprocessing never starts by itself: it is queued here and submitted at most ${s.max_in_flight} jobs at a time. Downstream results become reprocessable once their upstream results are current.`}
          >
            Stale results
          </PageTitle>
          <ErrorAlert error={error} />
          <Paper variant="outlined" sx={{ p: 2, mb: 2 }}>
            <Typography sx={{ mb: 1 }}>
              <b>Current approaches: </b>
              {s.approaches.map((a, i) => (
                <span key={a.stage}>
                  {i > 0 && " · "}
                  {a.stage} = <code>{a.current}</code> <Muted>({a.fingerprint})</Muted>
                </span>
              ))}
            </Typography>
            <Typography>
              <b>Reprocessing cost: </b>
              {plural(s.stages.integrate?.length ?? 0, "run")},{" "}
              {plural(s.stages.reduce?.length ?? 0, "dataset")},{" "}
              {plural(s.stages.downstream?.length ?? 0, "downstream result")}
              {(s.stages.xes?.length || s.stages.xes_reduce?.length) &&
                `, ${plural(s.stages.xes?.length ?? 0, "XES run")}, ${plural(s.stages.xes_reduce?.length ?? 0, "XES dataset")}`}{" "}
              stale.
            </Typography>
          </Paper>
          <Box>
            {STAGES.map((stage) => (
              <StageTable
                key={stage}
                stage={stage}
                items={s.stages[stage] ?? []}
                groups={s.groups}
                busy={pending}
                onReprocess={(targets) => queue({ kind: "reprocess", stage, targets })}
              />
            ))}
          </Box>
          {dialog}
        </>
      )}
    </Loaded>
  );
}
