import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { call, client, serverClient, visit } from "./client";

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
      // A fetch already under way is left to finish rather than restarted: a
      // slow one (the Datasets page) would otherwise never finish while jobs
      // keep the version moving. Its data may be a moment old; the next
      // change fetches again.
      queryClient.invalidateQueries(
        {
          predicate: (q) =>
            !["version", "stale"].includes(q.queryKey[0] as string) && q.meta?.live !== false,
        },
        { cancelRefetch: false },
      );
    }
    seen.current = current;
  }, [current, queryClient]);
  return version;
}

/** The build id stamped into the index.html this page was loaded from.
 * Absent under `npm run dev`, which serves its own index.html. */
export const ownBuild =
  document.querySelector<HTMLMetaElement>('meta[name="pal-build"]')?.content ?? null;

/** pal's version when this page was built (src/pal/version.py's scheme). */
export const ownVersion =
  document.querySelector<HTMLMetaElement>('meta[name="pal-version"]')?.content ?? null;

/**
 * Whether the server now serves a different frontend build than this page
 * runs. Layout reloads the page unless someone might be mid-edit.
 */
export function isOutdated(serverBuild: string | null | undefined): boolean {
  return Boolean(ownBuild && serverBuild && serverBuild !== ownBuild);
}

export function useStatus() {
  return useQuery({
    queryKey: ["status"],
    queryFn: () => call(client.GET("/api/status")),
  });
}

/** Who is logged in, and what they may do on each visit (`/api/me`). */
export function useMe() {
  return useQuery({
    queryKey: ["me"],
    queryFn: () => call(serverClient.GET("/api/me")),
    staleTime: 60_000,
    meta: { live: false },
  });
}

/** Whether this visit can be changed by whoever is logged in. True until
 * known (the server refuses what it must regardless). */
export function useCanEdit(): boolean {
  const me = useMe().data;
  if (!me || !visit) return true;
  return me.visits.find((v) => v.name === visit)?.can_edit ?? false;
}

/** Whether the visit's runs are locked (server.runs_locked), or this user
 * can only view the visit: their metadata (sample, chip, tags, notes, marks,
 * confirmation) can't be changed. */
export function useRunsLocked(): boolean {
  const canEdit = useCanEdit();
  return (useStatus().data?.runs_locked ?? false) || !canEdit;
}

export function useConfigOverview() {
  return useQuery({
    queryKey: ["config"],
    queryFn: () => call(client.GET("/api/config")),
  });
}

/** The visits the server serves (`/api/visits`), from any of them. */
export function useVisits() {
  return useQuery({
    queryKey: ["visits"],
    queryFn: () => call(serverClient.GET("/api/visits")),
    refetchInterval: 30_000,
  });
}
