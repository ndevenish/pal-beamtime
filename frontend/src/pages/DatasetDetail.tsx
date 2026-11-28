import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import Paper from "@mui/material/Paper";
import Popover from "@mui/material/Popover";
import TextField from "@mui/material/TextField";
import Typography from "@mui/material/Typography";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useNavigate, useParams } from "react-router";
import { call, client } from "../api/client";
import { ErrorAlert, Link, Loaded, Muted, PageTitle } from "../components/common";
import { useNotify } from "../components/notify";
import { useWho } from "../who";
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

/** The dataset's note (shown on its card above the buttons), edited in
 * place: saved straight to the config, as it changes no processing. */
function Note({ name, note }: { name: string; note: string }) {
  const [text, setText] = useState<string | null>(null);
  const { who } = useWho();
  const notify = useNotify();
  const queryClient = useQueryClient();
  const save = useMutation({
    mutationFn: (value: string) =>
      call(
        client.POST("/api/datasets/{name}/note", {
          params: { path: { name } },
          body: { note: value, who },
        }),
      ),
    onSuccess: () => {
      notify("Note saved");
      setText(null);
      queryClient.invalidateQueries();
    },
  });
  if (text === null)
    return (
      <Paper
        variant="outlined"
        sx={{ p: 1.5, mb: 2, display: "flex", gap: 1, alignItems: "flex-start" }}
      >
        <Typography
          sx={{ flexGrow: 1, whiteSpace: "pre-line", fontStyle: note ? "italic" : undefined }}
        >
          {note || <Muted>No note.</Muted>}
        </Typography>
        <Button size="small" onClick={() => setText(note)}>
          {note ? "Edit note" : "Add a note"}
        </Button>
      </Paper>
    );
  return (
    <Box
      component="form"
      sx={{ mb: 2 }}
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate(text);
      }}
    >
      <ErrorAlert error={save.error} title="Not saved." />
      <TextField
        label="Note"
        multiline
        minRows={2}
        fullWidth
        autoFocus
        value={text}
        onChange={(e) => setText(e.target.value)}
        helperText="Shown on the dataset's card above its buttons; it changes nothing about processing"
      />
      <Box sx={{ display: "flex", gap: 1, mt: 1 }}>
        <Button type="submit" variant="contained" disabled={save.isPending}>
          Save
        </Button>
        <Button onClick={() => setText(null)}>Cancel</Button>
      </Box>
    </Box>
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
