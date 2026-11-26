import CancelIcon from "@mui/icons-material/CancelOutlined";
import ReplayIcon from "@mui/icons-material/Replay";
import Box from "@mui/material/Box";
import IconButton from "@mui/material/IconButton";
import ToggleButton from "@mui/material/ToggleButton";
import ToggleButtonGroup from "@mui/material/ToggleButtonGroup";
import Tooltip from "@mui/material/Tooltip";
import { DataGrid, type GridColDef } from "@mui/x-data-grid";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router";
import { call, client, type Job } from "../api/client";
import { ErrorAlert, LogLink, Muted, PageTitle, StateChip, TargetLink } from "../components/common";
import { useQueue } from "../components/useQueue";
import { fmtTime } from "../format";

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
  const setFilter = (key: string, value: string) => {
    const next = new URLSearchParams(params);
    next.set(key, value);
    setParams(next);
  };

  const columns: GridColDef<Job>[] = [
    {
      field: "id",
      headerName: "Job",
      width: 70,
      type: "number",
      align: "left",
      headerAlign: "left",
    },
    { field: "stage", headerName: "Stage", width: 100 },
    {
      field: "target",
      headerName: "Target",
      width: 200,
      renderCell: ({ row }) => <TargetLink target={row.target} />,
    },
    {
      field: "state",
      headerName: "State",
      width: 100,
      renderCell: ({ row }) => <StateChip state={row.state} />,
    },
    { field: "approach", headerName: "Approach", width: 150 },
    { field: "requested_by", headerName: "By", width: 90 },
    {
      field: "created_at",
      headerName: "Created",
      width: 120,
      valueFormatter: (v: number) => fmtTime(v),
    },
    {
      field: "finished_at",
      headerName: "Finished",
      width: 120,
      valueFormatter: (v: number | null) => fmtTime(v),
    },
    { field: "backend_id", headerName: "Backend id", width: 110 },
    {
      field: "message",
      headerName: "Message",
      flex: 1,
      minWidth: 200,
      renderCell: ({ row }) => <Muted>{row.message ?? ""}</Muted>,
    },
    {
      field: "actions",
      headerName: "",
      width: 90,
      sortable: false,
      filterable: false,
      // Kept in view when the table scrolls sideways (see `sx` below)
      cellClassName: "pal-actions",
      headerClassName: "pal-actions",
      renderCell: ({ row }) => (
        <Box sx={{ display: "flex", gap: 1, alignItems: "center", height: "100%" }}>
          <LogLink jobId={row.id} />
          {ACTIVE.includes(row.state) && (
            <Tooltip title="Cancel">
              <IconButton size="small" aria-label="Cancel" onClick={() => cancel.mutate(row.id)}>
                <CancelIcon fontSize="small" />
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
      <ErrorAlert error={cancel.error ?? error} />
      <ErrorAlert error={jobs.error} title="Not refreshed:" />
      <DataGrid
        rows={jobs.data ?? []}
        columns={columns}
        loading={jobs.isPending}
        density="compact"
        autoHeight
        disableRowSelectionOnClick
        initialState={{ pagination: { paginationModel: { pageSize: 100 } } }}
        pageSizeOptions={[25, 50, 100]}
        localeText={{ noRowsLabel: "No jobs." }}
        // Render every column, so the sticky actions column is never dropped
        columnBufferPx={10_000}
        sx={{
          bgcolor: "background.paper",
          // Column pinning is a Pro feature: stick the actions to the right edge
          "& .pal-actions": {
            position: "sticky",
            right: 0,
            zIndex: 1,
            bgcolor: "background.paper",
            borderLeft: 1,
            borderLeftColor: "divider",
          },
        }}
      />
      {dialog}
    </>
  );
}
