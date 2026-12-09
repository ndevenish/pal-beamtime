import Alert from "@mui/material/Alert";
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
import { useStatus } from "../api/queries";
import { useSampleDisplays, type SampleLabel } from "../api/samples";
import {
  ErrorAlert,
  Link,
  Loaded,
  Muted,
  PageTitle,
  SectionTitle,
  StateChip,
} from "../components/common";
import { GroupToggle, useOpenGroups } from "../components/GroupToggle";
import { ACTIVE_JOBS } from "../components/jobLaunch";
import { useNotify } from "../components/notify";
import { RunsLockedAlert } from "../components/RunsLocked";
import { SuggestionChip } from "../components/Suggestion";
import { plural } from "../format";
import { useWho } from "../who";
import { common, groupLabel, groupRows } from "./runGroups";

type Item = Schemas["PendingItem"];

function CharacteriseCell({
  item,
  onUse,
  sampleLabel,
}: {
  item: Item;
  onUse?: (sample: string) => void;
  sampleLabel: SampleLabel;
}) {
  const { suggestion: s, characterise_job: job, run } = item;
  if (s) {
    return (
      <>
        <SuggestionChip suggestion={s} sampleName={sampleLabel(s.sample)} />{" "}
        {s.sample && !run.sample && onUse && (
          <Button variant="outlined" onClick={() => onUse(s.sample!)}>
            Use {sampleLabel(s.sample)}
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
  const status = useStatus();
  const locked = status.data?.runs_locked ?? false;
  const pending = useQuery({
    queryKey: ["pending"],
    queryFn: () => call(client.GET("/api/pending")),
  });
  const { samples, sampleLabel } = useSampleDisplays();
  const { who } = useWho();
  const notify = useNotify();
  const queryClient = useQueryClient();
  // Every resolvable run is selected unless someone unticks it
  const [unticked, setUnticked] = useState<Set<number>>(new Set());
  const { isOpen, toggle } = useOpenGroups();

  const confirm = useMutation({
    mutationFn: (runs: number[]) => call(client.POST("/api/confirm", { body: { runs, who } })),
    onSuccess: (r) => {
      notify(
        `Confirmed ${plural(r.confirmed.length, "run")}` +
          (r.refused.length ? `; ${r.refused.length} refused (metadata missing)` : ""),
        r.refused.length ? "warning" : "success",
        r.confirmed.length ? ACTIVE_JOBS : undefined,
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
      {({ items, groups, arriving, characterise: ch }) => {
        const candidates = ch.candidates.map((key) => sampleLabel(key)).join(", ");
        const spaceGroup = (s: Schemas["SampleRef"]) =>
          samples.get(s.key)?.space_group ?? s.space_group;
        const selectable = items.filter((i) => i.plan).map((i) => i.run.run);
        const selected = selectable.filter((r) => !unticked.has(r));
        const nSuggested = items.filter((i) => !i.run.sample && i.suggestion?.sample).length;
        const setTicked = (runs: number[], on: boolean) =>
          setUnticked((u) => {
            const next = new Set(u);
            for (const r of runs) {
              if (on) next.delete(r);
              else next.add(r);
            }
            return next;
          });
        const row = (item: Item, indent = false) => {
          const { run, plan } = item;
          const pad = indent ? { pl: 4 } : undefined;
          return (
            <TableRow key={run.run} hover>
              {!locked && (
                <TableCell padding="checkbox" sx={pad}>
                  {plan && (
                    <Checkbox
                      checked={!unticked.has(run.run)}
                      onChange={(e) => setTicked([run.run], e.target.checked)}
                    />
                  )}
                </TableCell>
              )}
              <TableCell sx={pad}>
                <Link to={`/runs/${run.run}`}>{run.run}</Link>
              </TableCell>
              <TableCell align="right">{run.n_frames ?? ""}</TableCell>
              {ch.enabled && (
                <TableCell sx={{ maxWidth: 320 }}>
                  <CharacteriseCell
                    item={item}
                    sampleLabel={sampleLabel}
                    onUse={
                      locked ? undefined : (sample) => assignSample.mutate({ run: run.run, sample })
                    }
                  />
                </TableCell>
              )}
              {plan ? (
                <>
                  <TableCell>{sampleLabel(plan.sample.key, plan.sample.name)}</TableCell>
                  <TableCell>{spaceGroup(plan.sample)}</TableCell>
                  <TableCell>{plan.sample.unit_cell.join(", ")}</TableCell>
                  <TableCell>
                    <Muted>{plan.geometry ?? "none"}</Muted>
                  </TableCell>
                  <TableCell>
                    <Muted>{plan.mask ?? "none"}</Muted>
                  </TableCell>
                  <TableCell>
                    <Muted>
                      {plan.n_images} {plan.make_nxs && "(NeXus, made from the h5 by pal)"}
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
        };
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
                    {candidates || "no samples (set characterise.samples)"}.
                  </>
                ) : (
                  <>
                    Every ready run is characterised once: a subset of {ch.max_images} images is
                    indexed{" "}
                    {ch.candidates.length > 0 && `against ${candidates} for runs with no sample`}
                    {ch.index_without_cell &&
                      (ch.candidates.length > 0 ? " and without a cell" : "without a cell")}
                    .
                  </>
                )}{" "}
                A suggestion only fills in the sample; you still confirm.
              </Typography>
            )}
            <RunsLockedAlert what="confirmed" />
            <ErrorAlert error={confirm.error ?? assignSample.error ?? applyAll.error} />
            {!locked && (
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
            )}
            <Box sx={{ overflowX: "auto" }}>
              <Table>
                <TableHead>
                  <TableRow>
                    {!locked && (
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
                    )}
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
                  {groupRows(items, (i) => i.run.run, groups).map(({ group, rows }) => {
                    if (!group || rows.length === 1) return rows.map((i) => row(i));
                    const runs = rows.filter((i) => i.plan).map((i) => i.run.run);
                    const ticked = runs.filter((r) => !unticked.has(r)).length;
                    const expanded = isOpen(group.first);
                    const plans = rows.map((i) => i.plan);
                    const sample = common(plans.map((p) => p?.sample.key ?? null));
                    const blocked = rows.length - runs.length;
                    const suggested = rows.filter(
                      (i) => !i.run.sample && i.suggestion?.sample,
                    ).length;
                    const frames = rows.reduce((n, i) => n + (i.run.n_frames ?? 0), 0);
                    const show = (value: string | null | undefined) =>
                      value === undefined ? (
                        <Muted>various</Muted>
                      ) : (
                        <Muted>{value ?? "none"}</Muted>
                      );
                    return [
                      <TableRow key={`group-${group.first}`} hover sx={{ bgcolor: "action.hover" }}>
                        {!locked && (
                          <TableCell padding="checkbox">
                            {runs.length > 0 && (
                              <Checkbox
                                checked={ticked === runs.length}
                                indeterminate={ticked > 0 && ticked < runs.length}
                                onChange={(e) => setTicked(runs, e.target.checked)}
                              />
                            )}
                          </TableCell>
                        )}
                        <TableCell sx={{ whiteSpace: "nowrap" }}>
                          <GroupToggle open={expanded} onClick={() => toggle(group.first)} />
                          {groupLabel(group, sampleLabel)}{" "}
                          <Muted>({plural(rows.length, "run")})</Muted>
                        </TableCell>
                        <TableCell align="right">{frames || ""}</TableCell>
                        {ch.enabled && (
                          <TableCell>
                            {suggested > 0 && <Muted>{plural(suggested, "suggestion")}</Muted>}
                          </TableCell>
                        )}
                        <TableCell>
                          {sample === undefined ? (
                            <Muted>various</Muted>
                          ) : (
                            sampleLabel(sample, plans[0]?.sample.name)
                          )}
                        </TableCell>
                        <TableCell>
                          {show(common(plans.map((p) => (p ? spaceGroup(p.sample) : null))))}
                        </TableCell>
                        <TableCell>
                          {show(common(plans.map((p) => p?.sample.unit_cell.join(", ") ?? null)))}
                        </TableCell>
                        <TableCell>{show(common(plans.map((p) => p?.geometry ?? null)))}</TableCell>
                        <TableCell>{show(common(plans.map((p) => p?.mask ?? null)))}</TableCell>
                        <TableCell />
                        <TableCell>
                          {blocked > 0 && (
                            <StateChip state="blocked" label={`${blocked} blocked`} />
                          )}
                        </TableCell>
                      </TableRow>,
                      ...(expanded ? rows.map((i) => row(i, true)) : []),
                    ];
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
            {status.data && !status.data.watching && arriving.length > 0 && (
              <Alert severity="info" sx={{ mb: 1 }}>
                File watching is off for this visit, so these won't become ready. Turn it on in{" "}
                <Link to="/config">Settings</Link> if their data is still coming.
              </Alert>
            )}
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
