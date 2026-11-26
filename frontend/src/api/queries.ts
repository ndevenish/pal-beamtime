import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { call, client } from "./client";

/** Queries shared by several pages. Pages with their own data query inline. */

/**
 * Poll the server's change counter and refetch the open page's data when it
 * moves. This is the only polling: other queries don't set refetchInterval.
 * A query opts out with `meta: { live: false }` (an editor whose form would be
 * reset), and Stale keeps its own slow interval because it is costly to compute.
 */
export function useLiveUpdates() {
  const queryClient = useQueryClient();
  const version = useQuery({
    queryKey: ["version"],
    queryFn: () => call(client.GET("/api/version")),
    refetchInterval: 2000,
  });
  const seen = useRef<string | undefined>(undefined);
  const current = version.data?.version;
  useEffect(() => {
    if (current === undefined) return;
    if (seen.current !== undefined && seen.current !== current) {
      queryClient.invalidateQueries({
        predicate: (q) =>
          !["version", "stale"].includes(q.queryKey[0] as string) && q.meta?.live !== false,
      });
    }
    seen.current = current;
  }, [current, queryClient]);
  return version;
}

export function useStatus() {
  return useQuery({
    queryKey: ["status"],
    queryFn: () => call(client.GET("/api/status")),
  });
}

export function useConfigOverview() {
  return useQuery({
    queryKey: ["config"],
    queryFn: () => call(client.GET("/api/config")),
  });
}
