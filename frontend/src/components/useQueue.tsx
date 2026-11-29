import { useMutation, useQueryClient } from "@tanstack/react-query";
import { call, client } from "../api/client";
import { useWho } from "../who";
import { launchToast } from "./jobLaunch";
import { useNotify } from "./notify";

/**
 * Queue jobs (`resubmit`: with current inputs, and with `force` even if done
 * with them; `reprocess`: only the stale ones), and toast which were launched
 * with links to their logs.
 */
export function useQueue() {
  const { who } = useWho();
  const queryClient = useQueryClient();
  const notify = useNotify();
  const mutation = useMutation({
    mutationFn: ({
      kind,
      stage,
      targets,
      runs,
      force = false,
    }: {
      kind: "resubmit" | "reprocess";
      stage: string;
      targets?: string[];
      /** resubmit only: a run list such as 1-5,8 */
      runs?: string;
      /** resubmit only: also targets already done with their current inputs */
      force?: boolean;
    }) =>
      call(
        kind === "resubmit"
          ? client.POST("/api/resubmit", {
              body: { stage, targets: targets ?? [], runs: runs ?? null, force, who },
            })
          : client.POST("/api/reprocess", { body: { stage, targets: targets ?? null, who } }),
      ),
    onSuccess: (r) => {
      const toast = launchToast(Object.entries(r.outcome));
      notify(toast?.message ?? "Nothing to do.", toast ? "success" : "info", toast?.link);
      queryClient.invalidateQueries();
    },
  });
  return { queue: mutation.mutate, pending: mutation.isPending, error: mutation.error };
}
