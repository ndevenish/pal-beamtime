import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import Checkbox from "@mui/material/Checkbox";
import Table from "@mui/material/Table";
import TableBody from "@mui/material/TableBody";
import TableCell from "@mui/material/TableCell";
import TableHead from "@mui/material/TableHead";
import TableRow from "@mui/material/TableRow";
import Typography from "@mui/material/Typography";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { call, client, type Schemas } from "../api/client";
import {
  ErrorAlert,
  Link,
  Loaded,
  Muted,
  PageTitle,
  SectionTitle,
  StateChip,
} from "../components/common";
import { useNotify } from "../components/notify";
import { SuggestionChip } from "../components/Suggestion";
import { plural } from "../format";
import { useWho } from "../who";

type Item = Schemas["PendingItem"];

function CharacteriseCell({ item, onUse }: { item: Item; onUse: (sample: string) => void }) {
  const { suggestion: s, characterise_job: job, run } = item;
  if (s) {
    return (
      <>
        <SuggestionChip suggestion={s} />{" "}
        {s.sample && !run.sample && (
          <Button variant="outlined" onClick={() => onUse(s.sample!)}>
            Use {s.sample}
          </Button>
        )}
        <Typography variant="body2" color="text.secondary">
          {s.summary}
        </Typography>
      </>
    );
  }
  if (job) {
    return (
      <>
        <StateChip state={job.state} /> {job.message && <Muted>{job.message}</Muted>}
      </>
    );
  }
  return run.sample ? null : <Muted>waiting</Muted>;
}

export default function Pending() {
  const pending = useQuery({
    queryKey: ["pending"],
    queryFn: () => call(client.GET("/api/pending")),
  });
  const { who } = useWho();
  const notify = useNotify();
  const queryClient = useQueryClient();
  // Every resolvable run is selected unless someone unticks it
  const [unticked, setUnticked] = useState<Set<number>>(new Set());

  const confirm = useMutation({
    mutationFn: (runs: number[]) => call(client.POST("/api/confirm", { body: { runs, who } })),
    onSuccess: (r) => {
      notify(
        `Confirmed ${plural(r.confirmed.length, "run")}` +
          (r.refused.length ? `; ${r.refused.length} refused (metadata missing)` : ""),
        r.refused.length ? "warning" : "success",
      );
      queryClient.invalidateQueries();
    },
  });
  const assignSample = useMutation({
    mutationFn: ({ run, sample }: { run: number; sample: string }) =>
      call(client.POST("/api/annotate", { body: { runs: String(run), sample, who } })),
    onSuccess: () => queryClient.invalidateQueries(),
  });
  const applyAll = useMutation({
    mutationFn: () => call(client.POST("/api/pending/apply-suggestions", { body: { who } })),
    onSuccess: (r) => {
      const n = Object.values(r.applied).reduce((a, runs) => a + runs.length, 0);
      notify(`Set the suggested sample on ${plural(n, "run")}`);
      queryClient.invalidateQueries();
    },
  });

  return (
    <Loaded query={pending}>
      {({ items, arriving, characterise: ch }) => {
        const selectable = items.filter((i) => i.plan).map((i) => i.run.run);
        const selected = selectable.filter((r) => !unticked.has(r));
        const nSuggested = items.filter((i) => !i.run.sample && i.suggestion?.sample).length;
        const toggle = (run: number) =>
          setUnticked((u) => {
            const next = new Set(u);
            if (next.has(run)) next.delete(run);
            else next.add(run);
            return next;
          });
        return (
          <>
            <PageTitle sub="Ready runs wait here until someone confirms the metadata below. Runs with missing metadata cannot be confirmed: fix them on the Runs page first. Confirmed runs are integrated automatically.">
              Pending confirmation
            </PageTitle>
            {ch.enabled && (
              <Typography color="text.secondary" sx={{ mb: 2, maxWidth: "80ch" }}>
                {ch.quicken ? (
                  <>
                    Every ready run is screened once with quicken (hits per frame). Runs with no
                    sample then are also matched against the cells of{" "}
                    {ch.candidates.join(", ") || "no samples (set characterise.samples)"}.
                  </>
                ) : (
                  <>
                    Every ready run is characterised once: a subset of {ch.max_images} images is
                    indexed{" "}
                    {ch.candidates.length > 0 &&
                      `against ${ch.candidates.join(", ")} for runs with no sample`}
                    {ch.index_without_cell &&
                      (ch.candidates.length > 0 ? " and without a cell" : "without a cell")}
                    .
                  </>
                )}{" "}
                A suggestion only fills in the sample; you still confirm.
              </Typography>
            )}
            <ErrorAlert error={confirm.error ?? assignSample.error ?? applyAll.error} />
            <Box sx={{ display: "flex", gap: 1, mb: 1.5 }}>
              <Button
                variant="contained"
                disabled={!selected.length || confirm.isPending}
                onClick={() => confirm.mutate(selected)}
              >
                Confirm {selected.length ? plural(selected.length, "run") : "selected"}
              </Button>
              {nSuggested > 0 && (
                <Button variant="outlined" onClick={() => applyAll.mutate()}>
                  Use the suggested sample for {plural(nSuggested, "run")}
                </Button>
              )}
            </Box>
            <Box sx={{ overflowX: "auto" }}>
              <Table>
                <TableHead>
                  <TableRow>
                    <TableCell padding="checkbox">
                      <Checkbox
                        checked={!!selectable.length && selected.length === selectable.length}
                        indeterminate={!!selected.length && selected.length < selectable.length}
                        disabled={!selectable.length}
                        onChange={(e) =>
                          setUnticked(e.target.checked ? new Set() : new Set(selectable))
                        }
                      />
                    </TableCell>
                    <TableCell>Run</TableCell>
                    <TableCell align="right">Frames</TableCell>
                    {ch.enabled && <TableCell>Characterise</TableCell>}
                    <TableCell>Sample</TableCell>
                    <TableCell>Space group</TableCell>
                    <TableCell>Unit cell</TableCell>
                    <TableCell>Geometry</TableCell>
                    <TableCell>Mask</TableCell>
                    <TableCell>Images</TableCell>
                    <TableCell>Problems</TableCell>
                  </TableRow>
                </TableHead>
                <TableBody>
                  {items.map((item) => {
                    const { run, plan } = item;
                    return (
                      <TableRow key={run.run} hover>
                        <TableCell padding="checkbox">
                          {plan && (
                            <Checkbox
                              checked={!unticked.has(run.run)}
                              onChange={() => toggle(run.run)}
                            />
                          )}
                        </TableCell>
                        <TableCell>
                          <Link to={`/runs/${run.run}`}>{run.run}</Link>
                        </TableCell>
                        <TableCell align="right">{run.n_frames ?? ""}</TableCell>
                        {ch.enabled && (
                          <TableCell sx={{ maxWidth: 320 }}>
                            <CharacteriseCell
                              item={item}
                              onUse={(sample) => assignSample.mutate({ run: run.run, sample })}
                            />
                          </TableCell>
                        )}
                        {plan ? (
                          <>
                            <TableCell>
                              {plan.sample.key} · {plan.sample.name}
                            </TableCell>
                            <TableCell>{plan.sample.space_group}</TableCell>
                            <TableCell>{plan.sample.unit_cell.join(", ")}</TableCell>
                            <TableCell>
                              <Muted>{plan.geometry ?? "none"}</Muted>
                            </TableCell>
                            <TableCell>
                              <Muted>{plan.mask ?? "none"}</Muted>
                            </TableCell>
                            <TableCell>
                              <Muted>
                                {plan.n_images}{" "}
                                {plan.make_nxs && "(NeXus, made from the h5 by pal)"}
                              </Muted>
                            </TableCell>
                            <TableCell />
                          </>
                        ) : (
                          <>
                            <TableCell colSpan={6} />
                            <TableCell>
                              <StateChip state="blocked" /> {item.problems.join("; ")}
                            </TableCell>
                          </>
                        )}
                      </TableRow>
                    );
                  })}
                  {!items.length && (
                    <TableRow>
                      <TableCell colSpan={11}>
                        <Muted>Nothing waiting.</Muted>
                      </TableCell>
                    </TableRow>
                  )}
                </TableBody>
              </Table>
            </Box>
            <SectionTitle>Still arriving ({arriving.length})</SectionTitle>
            <Box sx={{ display: "flex", gap: 1, flexWrap: "wrap" }}>
              {arriving.map((r) => (
                <Link key={r} to={`/runs/${r}`}>
                  {r}
                </Link>
              ))}
            </Box>
          </>
        );
      }}
    </Loaded>
  );
}
