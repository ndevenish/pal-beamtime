import type { Schemas } from "../api/client";
import { StateChip } from "./common";

const LABELS: Record<string, string> = {
  uncertain: "not decisive",
  mixed: "possibly mixed",
  none: "no candidate fits",
  no_hits: "no hits",
};

/** What characterisation suggests for a run's sample. */
export function SuggestionChip({ suggestion }: { suggestion: Schemas["SuggestionOut"] }) {
  return suggestion.verdict === "suggested" ? (
    <StateChip state="suggested" label={suggestion.sample} />
  ) : (
    <StateChip state={suggestion.verdict} label={LABELS[suggestion.verdict]} />
  );
}
