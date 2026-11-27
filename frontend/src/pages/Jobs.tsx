import CancelIcon from "@mui/icons-material/CancelOutlined";
import ReplayIcon from "@mui/icons-material/Replay";
import Alert from "@mui/material/Alert";
import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import IconButton from "@mui/material/IconButton";
import ToggleButton from "@mui/material/ToggleButton";
import ToggleButtonGroup from "@mui/material/ToggleButtonGroup";
import Tooltip from "@mui/material/Tooltip";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router";
import { call, client, type Job } from "../api/client";
import { DataTable, type Column } from "../components/DataTable";
import { ErrorAlert, LogLink, Muted, PageTitle, StateChip, TargetLink } from "../components/common";
import { useQueue } from "../components/useQueue";
import { useNotify } from "../components/notify";
import { fmtTime, plural } from "../format";
import { useWho } from "../who";

const ACTIVE = ["queued", "submitted", "running", "held"];
const STATES = { active: "active", failed: "failed", done: "done", all: "" };
const STAGES = ["characterise", "integrate", "reduce", "downstream"];

export default function Jobs() {
  const [params, setParams] = useSearchParams();
  const state = params.get("state") ?? "active";
  const stage = params.get("stage") ?? "";
  const jobs = useQuery({
    queryKey: ["jobs", state, stage],
    queryFn: () =>
      call(
        client.GET("/api/jobs", {
          params: { query: { state: state || undefined, stage: stage || undefined } },
        }),
      ),
  });
  const queryClient = useQueryClient();
  const cancel = useMutation({
    mutationFn: (id: number) =>
      call(client.POST("/api/jobs/{job_id}/cancel", { params: { path: { job_id: id } } })),
    onSuccess: () => queryClient.invalidateQueries(),
  });
  const { queue, error, dialog } = useQueue();
  const { who } = useWho();
  const notify = useNotify();
  // A held job is removed from condor and queued again (a failed one too)
  const retry = useMutation({
    mutationFn: async (ids: number[]) => {
      const outcomes: string[] = [];
      for (const id of ids) {
        const r = await call(
          client.POST("/api/jobs/{job_id}/retry", {
            params: { path: { job_id: id } },
            body: { who },
          }),
        );
        outcomes.push(...Object.values(r.outcome));
      }
      return outcomes;
    },
    onSuccess: (outcomes) => {
      const queued = outcomes.filter((o) => o.startsWith("queued")).length;
      notify(
        `Retried ${plural(queued, "job")}` +
          (queued < outcomes.length ? `; ${outcomes.length - queued} not queued` : ""),
      );
      queryClient.invalidateQueries();
    },
  });
  const held = (jobs.data ?? []).filter((j) => j.state === "held");
  const setFilter = (key: string, value: string) => {
    const next = new URLSearchParams(params);
    next.set(key, value);
    setParams(next);
  };

  const columns: Column<Job>[] = [
    {
      field: "id",
      headerName: "Job",
      width: 70,
      type: "number",
      align: "left",
    },
    { field: "stage", headerName: "Stage", width: 100 },
    {
      field: "target",
      headerName: "Target",
      width: 200,
      render: (row) => <TargetLink target={row.target} />,
    },
    {
      field: "state",
      headerName: "State",
      width: 100,
      render: (row) => <StateChip state={row.state} />,
    },
    { field: "approach", headerName: "Approach", width: 150 },
    { field: "requested_by", headerName: "By", width: 90 },
    {
      field: "created_at",
      headerName: "Created",
      width: 120,
      render: (row) => fmtTime(row.created_at),
    },
    {
      field: "finished_at",
      headerName: "Finished",
      width: 120,
      render: (row) => fmtTime(row.finished_at),
    },
    { field: "backend_id", headerName: "Backend id", width: 110 },
    {
      field: "message",
      headerName: "Message",
      minWidth: 200,
      render: (row) => <Muted>{row.message ?? ""}</Muted>,
    },
    {
      field: "actions",
      headerName: "",
      width: 90,
      sortable: false,
      // Kept in view when the table scrolls sideways
      stickyRight: true,
      render: (row) => (
        <Box sx={{ display: "flex", gap: 1, alignItems: "center", height: "100%" }}>
          <LogLink jobId={row.id} />
          {ACTIVE.includes(row.state) && (
            <Tooltip title="Cancel">
              <IconButton size="small" aria-label="Cancel" onClick={() => cancel.mutate(row.id)}>
                <CancelIcon fontSize="small" />
              </IconButton>
            </Tooltip>
          )}
          {row.state === "held" && (
            <Tooltip title="Remove from condor and queue again">
              <IconButton
                size="small"
                aria-label="Retry"
                disabled={retry.isPending}
                onClick={() => retry.mutate([row.id])}
              >
                <ReplayIcon fontSize="small" />
              </IconButton>
            </Tooltip>
          )}
          {row.state === "failed" && (
            <Tooltip title="Retry">
              <IconButton
                size="small"
                aria-label="Retry"
                onClick={() => queue({ kind: "resubmit", stage: row.stage, targets: [row.target] })}
              >
                <ReplayIcon fontSize="small" />
              </IconButton>
            </Tooltip>
          )}
        </Box>
      ),
    },
  ];

  return (
    <>
      <PageTitle>Jobs</PageTitle>
      <Box sx={{ display: "flex", gap: 2, mb: 2, flexWrap: "wrap" }}>
        <ToggleButtonGroup
          size="small"
          exclusive
          value={state}
          onChange={(_, v) => v !== null && setFilter("state", v)}
        >
          {Object.entries(STATES).map(([label, value]) => (
            <ToggleButton key={label} value={value}>
              {label}
            </ToggleButton>
          ))}
        </ToggleButtonGroup>
        <ToggleButtonGroup
          size="small"
          exclusive
          value={stage}
          onChange={(_, v) => v !== null && setFilter("stage", v)}
        >
          <ToggleButton value="">every stage</ToggleButton>
          {STAGES.map((s) => (
            <ToggleButton key={s} value={s}>
              {s}
            </ToggleButton>
          ))}
        </ToggleButtonGroup>
      </Box>
      {held.length > 0 && (
        <Alert
          severity="warning"
          sx={{ mb: 2 }}
          action={
            <Button
              color="inherit"
              size="small"
              disabled={retry.isPending}
              onClick={() => retry.mutate(held.map((j) => j.id))}
            >
              Retry all {held.length}
            </Button>
          }
        >
          {plural(held.length, "job")} held by condor. Retrying removes them and queues them again;
          set <code>backend.condor.avoid_hosts</code> first if a node is to blame.
        </Alert>
      )}
      <ErrorAlert error={cancel.error ?? retry.error ?? error} />
      <ErrorAlert error={jobs.error} title="Not refreshed:" />
      <DataTable
        rows={jobs.data ?? []}
        columns={columns}
        getRowId={(j) => j.id}
        loading={jobs.isPending}
        pageSize={300}
        noRows="No jobs."
      />
      {dialog}
    </>
  );
}
