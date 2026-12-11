import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import Checkbox from "@mui/material/Checkbox";
import Paper from "@mui/material/Paper";
import Table from "@mui/material/Table";
import TableBody from "@mui/material/TableBody";
import TableCell from "@mui/material/TableCell";
import TableHead from "@mui/material/TableHead";
import TableRow from "@mui/material/TableRow";
import Typography from "@mui/material/Typography";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { call, client, type TargetState } from "../api/client";
import { useCanEdit } from "../api/queries";
import { useSampleDisplays } from "../api/samples";
import {
  ErrorAlert,
  JobIdLink,
  JobText,
  Link,
  Loaded,
  Muted,
  PageTitle,
  SectionTitle,
  TargetLink,
} from "../components/common";
import { GroupToggle, useOpenGroups } from "../components/GroupToggle";
import { useQueue } from "../components/useQueue";
import { plural } from "../format";
import { datasetPath } from "./datasetInfo";
import { groupLabel, groupRows, type RunGroup } from "./runGroups";

const STAGES = ["integrate", "reduce", "downstream", "xes", "xes_reduce"] as const;

const runOf = (s: TargetState) =>
  s.target.startsWith("run:") ? Number(s.target.slice(4).split("@")[0]) : null;

function StageTable({
  stage,
  items,
  groups,
  onReprocess,
  busy,
}: {
  stage: string;
  items: TargetState[];
  groups: RunGroup[];
  onReprocess: (targets: string[]) => void;
  busy: boolean;
}) {
  const canEdit = useCanEdit();
  const [unticked, setUnticked] = useState<Set<string>>(new Set());
  const { isOpen, toggle } = useOpenGroups();
  const { sampleLabel } = useSampleDisplays();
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
        {s.target.startsWith("dataset:") ? (
          <Link to={datasetPath(s.target.slice("dataset:".length))}>{s.target}</Link>
        ) : (
          <TargetLink target={s.target} />
        )}
      </TableCell>
      <TableCell>
        <JobText text={s.detail} />
      </TableCell>
      <TableCell>
        {s.latest_job && (
          <>
            <JobIdLink jobId={s.latest_job.id} /> · {s.latest_job.approach} · {s.latest_job.state}
          </>
        )}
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
            disabled={!selected.length || busy || !canEdit}
            title={canEdit ? undefined : "View only: you can't change this visit"}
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
              {groupRows(items, runOf, groups).map(({ group, rows: members }) => {
                if (!group || members.length === 1) return members.map((m) => row(m));
                const targets = members.map((m) => m.target);
                const ticked = targets.filter((t) => !unticked.has(t)).length;
                const expanded = isOpen(group.first);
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
                      <GroupToggle open={expanded} onClick={() => toggle(group.first)} />
                      {groupLabel(group, sampleLabel)}{" "}
                      <Muted>({plural(members.length, "run")})</Muted>
                    </TableCell>
                    <TableCell>
                      {reasons.length === 1 ? (
                        <JobText text={reasons[0]} />
                      ) : (
                        <Muted>various</Muted>
                      )}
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
  const { queue, pending, error } = useQueue();
  return (
    <Loaded query={stale}>
      {(s) => (
        <>
          <PageTitle
            sub={`A result is stale when its approach is no longer current or its inputs changed (sample, geometry, mask, data files, upstream results). Reprocessing never starts by itself: it is queued here and submitted at most ${s.max_in_flight} jobs at a time${s.central_backend ? " (with the server's other visits, set in its visits file)" : ""}. Downstream results become reprocessable once their upstream results are current.`}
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
        </>
      )}
    </Loaded>
  );
}
