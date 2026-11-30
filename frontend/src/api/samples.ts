import { useQuery } from "@tanstack/react-query";
import { useCallback } from "react";
import { call, client, type Schemas } from "./client";

const EMPTY = new Map<string, Schemas["SampleDisplay"]>();

function indexSamples(rows: Record<string, Schemas["SampleDisplay"]>) {
  return new Map(Object.entries(rows));
}

export type SampleLabel = (key: string | null | undefined, fallback?: string) => string;

export function useSampleDisplays() {
  const query = useQuery({
    queryKey: ["samples"],
    queryFn: () => call(client.GET("/api/samples")),
    select: indexSamples,
  });
  const samples = query.data ?? EMPTY;
  const { isPending } = query;
  const sampleLabel: SampleLabel = useCallback(
    (key, fallback) =>
      key ? (samples.get(key)?.label ?? fallback ?? (isPending ? "…" : "Unknown sample")) : "",
    [samples, isPending],
  );
  return { samples, sampleLabel };
}
