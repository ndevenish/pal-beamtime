import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import Popover from "@mui/material/Popover";
import Typography from "@mui/material/Typography";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useNavigate, useParams } from "react-router";
import { call, client } from "../api/client";
import { ErrorAlert, Link, Loaded, PageTitle } from "../components/common";
import { NoteEditor } from "../components/NoteEditor";
import { DatasetCard } from "../components/datasetParts";
import { DatasetForm, valuesOf } from "./config/ConfigDatasets";
import { datasetPath, useReduceNow } from "./datasetInfo";

/** The rule editor for one dataset, in a popover; a rename moves the page
 * to the new name (and the dataset's results with it). */
function EditRule({ name }: { name: string }) {
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  const navigate = useNavigate();
  const page = useQuery({
    queryKey: ["config", "datasets"],
    queryFn: () => call(client.GET("/api/config/datasets")),
    enabled: anchor !== null,
    meta: { live: false },
  });
  return (
    <>
      <Button variant="outlined" onClick={(e) => setAnchor(e.currentTarget)}>
        Edit rule
      </Button>
      <Popover
        open={anchor !== null}
        anchorEl={anchor}
        onClose={() => setAnchor(null)}
        anchorOrigin={{ vertical: "bottom", horizontal: "right" }}
        transformOrigin={{ vertical: "top", horizontal: "right" }}
      >
        <Box sx={{ p: 2, width: "min(720px, calc(100vw - 32px))" }}>
          <Typography variant="h2" sx={{ mb: 1 }}>
            Edit {name}
          </Typography>
          <Loaded query={page}>
            {(p) => {
              const row = p.rows.find((r) => r.name === name);
              return row ? (
                <DatasetForm
                  key={p.base_hash}
                  page={p}
                  original={name}
                  initial={valuesOf(row)}
                  onSaved={(saved) => {
                    setAnchor(null);
                    if (saved !== name) navigate(datasetPath(saved), { replace: true });
                  }}
                />
              ) : (
                <Typography>{name} is no longer in the config.</Typography>
              );
            }}
          </Loaded>
        </Box>
      </Popover>
    </>
  );
}

/** The dataset's note, shown on its card above the buttons. */
function Note({ name, note }: { name: string; note: string }) {
  return (
    <NoteEditor
      note={note}
      save={(value, who) =>
        call(
          client.POST("/api/datasets/{name}/note", {
            params: { path: { name } },
            body: { note: value, who },
          }),
        )
      }
      helperText="Shown on the dataset's card above its buttons; it changes nothing about processing"
    />
  );
}

export default function DatasetDetail() {
  const name = useParams().name ?? "";
  const datasets = useQuery({
    queryKey: ["datasets"],
    queryFn: () => call(client.GET("/api/datasets")),
  });
  const reduce = useReduceNow();
  return (
    <Loaded query={datasets}>
      {(list) => {
        const d = list.find((x) => x.name === name);
        return (
          <>
            <Box sx={{ display: "flex", gap: 2, alignItems: "flex-start" }}>
              <Box sx={{ flexGrow: 1 }}>
                <PageTitle sub={<Link to="/datasets">All datasets</Link>}>{name}</PageTitle>
              </Box>
              {d && <EditRule name={d.name} />}
            </Box>
            <ErrorAlert error={reduce.error} />
            {d && <Note name={d.name} note={typeof d.rule.note === "string" ? d.rule.note : ""} />}
            {d ? (
              <DatasetCard
                d={d}
                onPage
                onReduce={(stage) => reduce.mutate({ name: d.name, stage })}
              />
            ) : (
              <Typography>
                There is no dataset called {name} (it may have been renamed or removed).{" "}
                <Link to="/datasets">Back to Datasets</Link>
              </Typography>
            )}
          </>
        );
      }}
    </Loaded>
  );
}
