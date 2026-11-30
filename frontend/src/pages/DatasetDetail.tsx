import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import Dialog from "@mui/material/Dialog";
import DialogActions from "@mui/material/DialogActions";
import DialogContent from "@mui/material/DialogContent";
import DialogTitle from "@mui/material/DialogTitle";
import Popover from "@mui/material/Popover";
import Typography from "@mui/material/Typography";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useLocation, useNavigate, useParams } from "react-router";
import { call, client } from "../api/client";
import { ErrorAlert, Link, Loaded, PageTitle } from "../components/common";
import { useNotify } from "../components/notify";
import { NoteEditor } from "../components/NoteEditor";
import { DatasetCard } from "../components/datasetParts";
import { DatasetForm, valuesOf } from "./config/ConfigDatasets";
import { datasetPath, useReduceNow } from "./datasetInfo";
import { useWho } from "../who";

function DeleteDataset({
  name,
  baseHash,
  onDeleted,
}: {
  name: string;
  baseHash: string;
  onDeleted: () => void;
}) {
  const [preview, setPreview] = useState<Awaited<ReturnType<typeof getDeletePreview>> | null>(null);
  const [error, setError] = useState<unknown>(null);
  const queryClient = useQueryClient();
  const { who } = useWho();
  const notify = useNotify();
  const check = useMutation({
    mutationFn: () => getDeletePreview(name, baseHash),
    onSuccess: (result) => {
      setError(null);
      setPreview(result);
    },
    onError: setError,
  });
  const remove = useMutation({
    mutationFn: () =>
      call(
        client.POST("/api/config/commit", {
          body: {
            new_text: preview!.new_text,
            base_hash: preview!.base_hash,
            message: `Delete dataset ${name}`,
            who,
            delete_dataset: name,
            delete_outputs: preview!.delete_outputs,
          },
        }),
      ),
    onSuccess: () => {
      setError(null);
      notify(`Deleted dataset ${name} and its outputs`);
      queryClient.invalidateQueries();
      queryClient.removeQueries({ queryKey: ["dimple-snapshot"] });
      onDeleted();
    },
    onError: setError,
  });
  return (
    <>
      <ErrorAlert error={error} title="Dataset not deleted." />
      <Button color="error" disabled={check.isPending || !baseHash} onClick={() => check.mutate()}>
        {check.isPending ? "Checking…" : `Delete ${name}…`}
      </Button>
      <Dialog open={preview !== null} onClose={() => setPreview(null)} maxWidth="sm" fullWidth>
        <DialogTitle>Delete dataset {name}?</DialogTitle>
        <DialogContent dividers>
          <Typography sx={{ mb: 1 }}>
            This removes the dataset rule, its reduction and XES-reduction results, and its
            downstream dimple outputs, including maps and MTZ files. The listed directories will be
            deleted:
          </Typography>
          {preview?.delete_outputs.length ? (
            <Box component="ul" sx={{ mt: 0, pl: 3 }}>
              {preview.delete_outputs.map((item) => (
                <li key={item}>
                  <Typography component="code" variant="body2">
                    {item}
                  </Typography>
                </li>
              ))}
            </Box>
          ) : (
            <Typography color="text.secondary">No output directories were found.</Typography>
          )}
          <ErrorAlert error={remove.error} title="Could not delete dataset." />
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setPreview(null)} disabled={remove.isPending}>
            Cancel
          </Button>
          <Button
            color="error"
            variant="contained"
            onClick={() => remove.mutate()}
            disabled={remove.isPending}
          >
            {remove.isPending ? "Deleting…" : "Delete dataset and outputs"}
          </Button>
        </DialogActions>
      </Dialog>
    </>
  );
}

function getDeletePreview(name: string, baseHash: string) {
  return call(
    client.POST("/api/config/datasets/delete/preview", {
      body: { key: name, base_hash: baseHash },
    }),
  );
}

/** The rule editor for one dataset, in a popover; a rename moves the page
 * to the new name (and the dataset's results with it). */
function EditRule({ name }: { name: string }) {
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  const navigate = useNavigate();
  const { search } = useLocation();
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
                    if (saved !== name) navigate(datasetPath(saved) + search, { replace: true });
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
  const navigate = useNavigate();
  const listPath = "/datasets" + useLocation().search;
  const datasets = useQuery({
    queryKey: ["datasets"],
    queryFn: () => call(client.GET("/api/datasets")),
  });
  const config = useQuery({
    queryKey: ["config", "datasets"],
    queryFn: () => call(client.GET("/api/config/datasets")),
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
                <PageTitle sub={<Link to={listPath}>All datasets</Link>}>{name}</PageTitle>
              </Box>
              {d && (
                <Box
                  sx={{ display: "flex", flexDirection: "column", alignItems: "flex-end", gap: 1 }}
                >
                  <EditRule name={d.name} />
                  <DeleteDataset
                    name={d.name}
                    baseHash={config.data?.base_hash ?? ""}
                    onDeleted={() => navigate(listPath, { replace: true })}
                  />
                </Box>
              )}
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
                <Link to={listPath}>Back to Datasets</Link>
              </Typography>
            )}
          </>
        );
      }}
    </Loaded>
  );
}
