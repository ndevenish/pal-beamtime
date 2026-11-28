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

function StageTable({
  stage,
  items,
  onReprocess,
  busy,
}: {
  stage: string;
  items: TargetState[];
  onReprocess: (targets: string[]) => void;
  busy: boolean;
}) {
  const [unticked, setUnticked] = useState<Set<string>>(new Set());
  const all = items.map((s) => s.target);
  const selected = all.filter((t) => !unticked.has(t));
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
              {items.map((s) => (
                <TableRow key={s.target} hover>
                  <TableCell padding="checkbox">
                    <Checkbox
                      checked={!unticked.has(s.target)}
                      onChange={() =>
                        setUnticked((u) => {
                          const next = new Set(u);
                          if (next.has(s.target)) next.delete(s.target);
                          else next.add(s.target);
                          return next;
                        })
                      }
                    />
                  </TableCell>
                  <TableCell>
                    <TargetLink target={s.target} />
                  </TableCell>
                  <TableCell>{s.detail}</TableCell>
                  <TableCell>
                    {s.latest_job &&
                      `${s.latest_job.id} · ${s.latest_job.approach} · ${s.latest_job.state}`}
                  </TableCell>
                </TableRow>
              ))}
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
