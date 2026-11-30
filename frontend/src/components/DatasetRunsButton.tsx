import Box from "@mui/material/Box";
import ButtonBase from "@mui/material/ButtonBase";
import Popover from "@mui/material/Popover";
import Typography from "@mui/material/Typography";
import { useQuery } from "@tanstack/react-query";
import { useState, type MouseEvent } from "react";
import { call, client } from "../api/client";
import { useSampleDisplays } from "../api/samples";
import { plural } from "../format";
import { groupLabel } from "../pages/runGroups";
import { Link, Loaded, StateChip } from "./common";

function DatasetRuns({ name, xes }: { name: string; xes: boolean }) {
  const { sampleLabel } = useSampleDisplays();
  const groups = useQuery({
    queryKey: ["datasets", name, "runs", xes],
    queryFn: ({ signal }) =>
      call(
        client.GET("/api/datasets/{name}/runs", {
          params: { path: { name }, query: { xes } },
          signal,
        }),
      ),
  });
  return (
    <Loaded query={groups}>
      {(rows) =>
        rows.length === 0 ? (
          <Typography variant="body2">No member runs</Typography>
        ) : (
          <Box component="ul" sx={{ listStyle: "none", p: 0, m: 0, display: "grid", gap: 0.75 }}>
            {[...rows].reverse().map((group) => (
              <li key={group.first}>
                {group.first === group.last ? (
                  <Link to={`/runs/${group.first}`}>{groupLabel(group, sampleLabel)}</Link>
                ) : (
                  <details>
                    <Box component="summary" sx={{ cursor: "pointer" }}>
                      {groupLabel(group, sampleLabel)}
                    </Box>
                    <Box sx={{ display: "flex", flexWrap: "wrap", gap: 1, ml: 2, mt: 0.5 }}>
                      {Array.from({ length: group.last - group.first + 1 }, (_, i) => {
                        const run = group.last - i;
                        return (
                          <Link key={run} to={`/runs/${run}`}>
                            {run}
                          </Link>
                        );
                      })}
                    </Box>
                  </details>
                )}
              </li>
            ))}
          </Box>
        )
      }
    </Loaded>
  );
}

export function DatasetRunsButton({
  name,
  count,
  xes = false,
  label = plural(count, "run"),
  state,
}: {
  name: string;
  count: number;
  xes?: boolean;
  label?: string;
  state?: string;
}) {
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  const title = xes ? "Runs with Jungfrau data" : "Dataset runs";
  const onClick = (e: MouseEvent<HTMLElement>) => setAnchor(e.currentTarget);
  const trigger = {
    onClick,
    title,
    "aria-haspopup": "dialog" as const,
    "aria-expanded": anchor !== null,
  };
  return (
    <Box component="span" sx={{ position: "relative", zIndex: 1 }}>
      {state !== undefined ? (
        <StateChip state={state} label={label} {...trigger} />
      ) : (
        <ButtonBase
          {...trigger}
          sx={{
            font: "inherit",
            color: "inherit",
            textDecoration: "underline",
            textUnderlineOffset: "0.15em",
            "&:hover, &.Mui-focusVisible": { color: "primary.main" },
          }}
        >
          {label}
        </ButtonBase>
      )}
      <Popover
        open={anchor !== null}
        anchorEl={anchor}
        onClose={() => setAnchor(null)}
        anchorOrigin={{ vertical: "bottom", horizontal: "left" }}
        slotProps={{ paper: { role: "dialog", "aria-label": title } }}
      >
        {anchor && (
          <Box sx={{ p: 2, width: "min(400px, calc(100vw - 32px))" }}>
            <Typography variant="h3" sx={{ mb: 1 }}>
              {title} · {plural(count, "run")}
            </Typography>
            <DatasetRuns name={name} xes={xes} />
          </Box>
        )}
      </Popover>
    </Box>
  );
}
