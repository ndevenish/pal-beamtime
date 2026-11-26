import { useQuery } from "@tanstack/react-query";
import { call, client } from "./client";

/** Queries shared by several pages. Pages with their own data query inline. */

export function useStatus() {
  return useQuery({
    queryKey: ["status"],
    queryFn: () => call(client.GET("/api/status")),
    refetchInterval: 5000,
  });
}

export function useConfigOverview() {
  return useQuery({
    queryKey: ["config"],
    queryFn: () => call(client.GET("/api/config")),
  });
}
