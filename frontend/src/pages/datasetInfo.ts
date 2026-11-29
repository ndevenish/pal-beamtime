/** Helpers shared by the Datasets listing and the dataset page. */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { call, client, type Schemas } from "../api/client";
import { launchToast } from "../components/jobLaunch";
import { useNotify } from "../components/notify";
import { useWho } from "../who";

type Dataset = Schemas["DatasetOut"];

/** The product whose dimple result the card shows: `all` if it has one. */
export function dimpleProduct(d: Dataset): { label: string; jobId: number } | null {
  const done = d.products.filter((p) => p.downstream.latest_job?.state === "done");
  const p = done.find((p) => p.label === "all") ?? done[0];
  return p ? { label: p.label, jobId: p.downstream.latest_job!.id } : null;
}

/** What a dataset is reduced for (config.DatasetRule.kind). */
export function datasetKind(d: Dataset): "both" | "diffraction" | "xes" {
  const kind = d.rule.kind;
  return kind === "xes" || kind === "diffraction" ? kind : "both";
}

/** When anything last happened to a dataset's reduce, XES reduce or dimple
 * jobs (seconds), for sorting by activity; 0 if nothing has. */
export function lastActivity(d: Dataset): number {
  const jobs = [
    ...d.reduce_jobs,
    ...(d.xes?.jobs ?? []),
    ...d.products.flatMap((p) => (p.downstream.latest_job ? [p.downstream.latest_job] : [])),
  ];
  return Math.max(0, ...jobs.map((j) => j.finished_at ?? j.started_at ?? j.created_at));
}

/** The URL of a dataset's own page. */
export const datasetPath = (name: string) => `/datasets/${encodeURIComponent(name)}`;

/** "Reduce now" for a dataset (POST /api/datasets/{name}/reduce): over the
 * runs ready so far if it is incomplete. */
export function useReduceNow() {
  const { who } = useWho();
  const notify = useNotify();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ name, stage }: { name: string; stage: "reduce" | "xes_reduce" }) =>
      call(
        client.POST("/api/datasets/{name}/reduce", {
          params: { path: { name } },
          body: { who, stage },
        }),
      ),
    onSuccess: (r) => {
      const toast = launchToast(Object.entries(r.outcome));
      notify(toast?.message ?? "Nothing to do.", toast ? "success" : "info", toast?.link);
      queryClient.invalidateQueries();
    },
  });
}
