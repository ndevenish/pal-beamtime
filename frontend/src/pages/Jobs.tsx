import CancelIcon from "@mui/icons-material/CancelOutlined";
import ArchiveIcon from "@mui/icons-material/ArchiveOutlined";
import MoreVertIcon from "@mui/icons-material/MoreVert";
import PauseIcon from "@mui/icons-material/Pause";
import PlayArrowIcon from "@mui/icons-material/PlayArrow";
import ReplayIcon from "@mui/icons-material/Replay";
import UnarchiveIcon from "@mui/icons-material/UnarchiveOutlined";
import Alert from "@mui/material/Alert";
import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import Dialog from "@mui/material/Dialog";
import DialogActions from "@mui/material/DialogActions";
import DialogContent from "@mui/material/DialogContent";
import DialogTitle from "@mui/material/DialogTitle";
import FormControlLabel from "@mui/material/FormControlLabel";
import IconButton from "@mui/material/IconButton";
import Menu from "@mui/material/Menu";
import MenuItem from "@mui/material/MenuItem";
import Switch from "@mui/material/Switch";
import ToggleButton from "@mui/material/ToggleButton";
import ToggleButtonGroup from "@mui/material/ToggleButtonGroup";
import Tooltip from "@mui/material/Tooltip";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type MouseEvent } from "react";
import { useSearchParams } from "react-router";
import { call, client, type Job } from "../api/client";
import { useCanEdit } from "../api/queries";
import { DataTable, type Column, type Selection } from "../components/DataTable";
import {
  ACTIVE_JOB_STATES,
  ErrorAlert,
  JobIdLink,
  JobText,
  LogLink,
  Muted,
  PageTitle,
  JobStateChip,
  SUSPECT_ROW_SX,
  TargetLink,
  DatasetLinks,
} from "../components/common";
import { launchToast } from "../components/jobLaunch";
import { useNotify } from "../components/notify";
import { fmtTime, plural } from "../format";
import { useWho } from "../who";

const STATES = { active: "active", failed: "failed", done: "done", all: "" };
const STAGES = [
  "characterise",
  "integrate",
  "reduce",
  "downstream",
  "xes",
  "xes_reduce",
  "xes_calibrate",
];

type QueueAction = Job["queue_actions"][number];

const QUEUE_ACTIONS: Record<QueueAction, { label: string; success: string }> = {
  promote: { label: "Promote to top of queue", success: "Job promoted" },
  boost_condor: {
    label: "Boost HTCondor priority (+10)",
    success: "HTCondor priority raised by 10",
  },
  move_to_frontend: { label: "Move to PAL and promote", success: "Job moved to PAL and promoted" },
  move_to_backend: {
    label: "Move to default backend and promote",
    success: "Job moved to the default backend and promoted",
  },
};

export default function Jobs() {
  const [params, setParams] = useSearchParams();
  const state = params.get("state") ?? "active";
  const stage = params.get("stage") ?? "";
  // Failed or cancelled jobs a person has cleared are hidden unless asked for
  const showCleared = params.get("cleared") === "1";
  const jobs = useQuery({
    queryKey: ["jobs", state, stage, showCleared],
    queryFn: () =>
      call(
        client.GET("/api/jobs", {
          params: {
            query: {
              state: state || undefined,
              stage: stage || undefined,
              include_cleared: showCleared,
            },
          },
        }),
      ),
  });
  const queryClient = useQueryClient();
  const cancel = useMutation({
    mutationFn: (id: number) =>
      call(client.POST("/api/jobs/{job_id}/cancel", { params: { path: { job_id: id } } })),
    onSuccess: () => queryClient.invalidateQueries(),
  });
  const { who } = useWho();
  const canEdit = useCanEdit();
  const notify = useNotify();
  const [queueMenu, setQueueMenu] = useState<{ anchor: HTMLElement; id: number } | null>(null);
  const queueJob = jobs.data?.find((job) => job.id === queueMenu?.id);
  const openQueue = (event: MouseEvent<HTMLElement>, id: number) =>
    setQueueMenu({ anchor: event.currentTarget, id });
  const changeQueue = useMutation({
    mutationFn: ({ id, action }: { id: number; action: QueueAction }) =>
      call(
        client.POST("/api/jobs/{job_id}/queue", {
          params: { path: { job_id: id } },
          body: { action, who },
        }),
      ),
    onSuccess: (_, { action }) => notify(QUEUE_ACTIONS[action].success),
    onSettled: () => queryClient.invalidateQueries(),
  });
  const clear = useMutation({
    mutationFn: ({ ids, cleared }: { ids: number[]; cleared: boolean }) =>
      call(client.POST("/api/jobs/clear", { body: { ids, cleared, who } })),
    onSuccess: (r, { cleared }) => {
      if (cleared) setSelected(new Set());
      notify(`${plural(r.changed, "job")} ${cleared ? "cleared" : "brought back"}`);
      queryClient.invalidateQueries();
    },
  });
  const clearable = (jobs.data ?? []).filter(
    (j) => (j.state === "failed" || j.state === "cancelled") && !j.cleared_at,
  );
  // A held job is removed from condor and queued again (a failed one too);
  // the old job is cleared unless its target couldn't be queued
  const retry = useMutation({
    mutationFn: async (ids: number[]) => {
      const outcomes: [string, string][] = [];
      for (const id of ids) {
        const r = await call(
          client.POST("/api/jobs/{job_id}/retry", {
            params: { path: { job_id: id } },
            body: { who },
          }),
        );
        outcomes.push(...Object.entries(r.outcome));
      }
      return outcomes;
    },
    onSuccess: (outcomes) => {
      setSelected(new Set());
      const toast = launchToast(outcomes);
      const results = outcomes.map(([, result]) => result);
      const queued = results.filter((o) => o.startsWith("queued")).length;
      const notQueued = results.filter((o) => o.startsWith("not queued"));
      const already = results.length - queued - notQueued.length;
      const remaining = [
        already && `${already} already queued or done`,
        notQueued.length === 1 && notQueued[0],
        notQueued.length > 1 && `${notQueued.length} not queued, e.g. ${notQueued[0]}`,
      ].filter(Boolean);
      notify(
        <>
          {toast?.message ?? `Retried ${plural(queued, "job")}`}
          {remaining.length > 0 && <JobText text={`; ${remaining.join("; ")}`} />}
        </>,
        "success",
        toast?.link,
      );
      queryClient.invalidateQueries();
    },
  });
  const held = (jobs.data ?? []).filter((j) => j.state === "held");
  const condorHeld = held.filter((j) => j.held_by === null);
  const personHeld = held.filter((j) => j.held_by !== null);
  // Failed jobs can be ticked and retried together, and active ones
  // cancelled together (shift-click ticks a range). Only the ticked jobs
  // still shown count, so a job that has gone from the list isn't acted on.
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const failed = (jobs.data ?? []).filter((j) => j.state === "failed");
  const active = (jobs.data ?? []).filter((j) => ACTIVE_JOB_STATES.includes(j.state));
  const selectable = state === "failed" ? failed : state === "active" ? active : [];
  const ticked = selectable.filter((j) => selected.has(j.id)).map((j) => j.id);
  const tickedJobs = selectable.filter((j) => selected.has(j.id));
  const holdable = tickedJobs.filter((j) => !j.held_by && j.state !== "running");
  const releasable = tickedJobs.filter((j) => j.held_by !== null);
  const setMany = (ids: number[], on: boolean) => {
    const next = new Set(selected);
    for (const id of ids) {
      if (on) next.add(id);
      else next.delete(id);
    }
    setSelected(next);
  };
  const toggle = (ids: number[]) => setMany(ids, !ids.every((id) => selected.has(id)));
  const selection: Selection<Job> | undefined =
    selectable.length > 0 && canEdit
      ? {
          checked: (j) => selected.has(j.id),
          onToggle: (j) => toggle([j.id]),
          onSetMany: (rows, on) =>
            setMany(
              rows.map((j) => j.id),
              on,
            ),
          all: ticked.length === 0 ? false : ticked.length === selectable.length ? true : "some",
          onToggleAll: () => toggle(selectable.map((j) => j.id)),
        }
      : undefined;
  const [confirmCancel, setConfirmCancel] = useState(false);
  const cancelMany = useMutation({
    mutationFn: (ids: number[]) => call(client.POST("/api/jobs/cancel", { body: { ids, who } })),
    onSuccess: (r) => {
      setSelected(new Set());
      setConfirmCancel(false);
      notify(`Cancelled ${plural(r.changed, "job")}`);
      queryClient.invalidateQueries();
    },
  });
  const holdOne = useMutation({
    mutationFn: (id: number) =>
      call(
        client.POST("/api/jobs/{job_id}/hold", { params: { path: { job_id: id } }, body: { who } }),
      ),
    onSuccess: () => {
      notify("Job held");
      queryClient.invalidateQueries();
    },
  });
  const releaseOne = useMutation({
    mutationFn: (id: number) =>
      call(
        client.POST("/api/jobs/{job_id}/unhold", {
          params: { path: { job_id: id } },
          body: { who },
        }),
      ),
    onSuccess: () => {
      notify("Job released");
      queryClient.invalidateQueries();
    },
  });
  const holdMany = useMutation({
    mutationFn: (ids: number[]) =>
      call(client.POST("/api/jobs/hold", { body: { ids, held: true, who } })),
    onSuccess: (r) => {
      setSelected(new Set());
      notify(`Held ${plural(r.changed, "job")}`);
      queryClient.invalidateQueries();
    },
  });
  const releaseMany = useMutation({
    mutationFn: (ids: number[]) =>
      call(client.POST("/api/jobs/hold", { body: { ids, held: false, who } })),
    onSuccess: (r) => {
      setSelected(new Set());
      notify(`Released ${plural(r.changed, "job")}`);
      queryClient.invalidateQueries();
    },
  });
  const setFilter = (key: string, value: string) => {
    const next = new URLSearchParams(params);
    next.set(key, value);
    setParams(next);
  };

  // Minimum widths only: every column widens to fit its content rather
  // than truncating it, and the table scrolls sideways if need be
  const columns: Column<Job>[] = [
    {
      field: "id",
      headerName: "Job",
      minWidth: 70,
      type: "number",
      align: "left",
      render: (row) => <JobIdLink jobId={row.id} />,
    },
    { field: "stage", headerName: "Stage", minWidth: 100 },
    {
      field: "target",
      headerName: "Target",
      minWidth: 120,
      render: (row) => <TargetLink target={row.target} />,
    },
    {
      field: "state",
      headerName: "State",
      minWidth: 100,
      render: (row) => (
        <Box sx={{ display: "flex", alignItems: "center", gap: 1 }}>
          <JobStateChip job={row} />
          {row.state === "queued" && row.promoted_at !== null && <Muted>Promoted</Muted>}
          {row.held_by !== null && <Muted>Held by {row.held_by}</Muted>}
        </Box>
      ),
    },
    { field: "approach", headerName: "Approach", minWidth: 100 },
    {
      field: "demanded_by",
      headerName: "Wanted by",
      minWidth: 120,
      sortable: false,
      render: (row) => <DatasetLinks names={row.demanded_by} />,
    },
    { field: "requested_by", headerName: "By", minWidth: 60 },
    {
      field: "created_at",
      headerName: "Created",
      minWidth: 120,
      render: (row) => fmtTime(row.created_at),
    },
    {
      field: "started_at",
      headerName: "Started running",
      minWidth: 120,
      render: (row) => fmtTime(row.started_at),
    },
    {
      field: "finished_at",
      headerName: "Finished",
      minWidth: 120,
      render: (row) => fmtTime(row.finished_at),
    },
    {
      field: "backend",
      headerName: "Backend",
      minWidth: 90,
      value: (row) => row.queued_backend ?? row.backend,
      render: (row) => {
        const backend = row.queued_backend ?? row.backend;
        return backend === "frontend" ? "PAL" : backend;
      },
    },
    { field: "backend_id", headerName: "Backend id", minWidth: 90 },
    {
      field: "message",
      headerName: "Message",
      minWidth: 200,
      render: (row) => <Muted>{row.message ?? ""}</Muted>,
    },
    {
      field: "actions",
      headerName: "",
      width: 120,
      sortable: false,
      // Kept in view when the table scrolls sideways
      stickyRight: true,
      render: (row) => (
        <Box sx={{ display: "flex", gap: 1, alignItems: "center", height: "100%" }}>
          <LogLink jobId={row.id} />
          {canEdit && row.queue_actions.length > 0 && (
            <Tooltip title="Queue actions">
              <IconButton
                size="small"
                aria-label={`Queue actions for job ${row.id}`}
                aria-haspopup="menu"
                aria-expanded={queueMenu?.id === row.id}
                disabled={changeQueue.isPending}
                onClick={(event) => openQueue(event, row.id)}
              >
                <MoreVertIcon fontSize="small" />
              </IconButton>
            </Tooltip>
          )}
          {canEdit && ACTIVE_JOB_STATES.includes(row.state) && (
            <Tooltip title="Cancel">
              <IconButton size="small" aria-label="Cancel" onClick={() => cancel.mutate(row.id)}>
                <CancelIcon fontSize="small" />
              </IconButton>
            </Tooltip>
          )}
          {canEdit &&
            !row.held_by &&
            row.state !== "running" &&
            ACTIVE_JOB_STATES.includes(row.state) && (
              <Tooltip
                title={
                  row.state === "held"
                    ? "Hold: remove from condor; it stays held until released"
                    : "Hold: won't run until released"
                }
              >
                <IconButton
                  size="small"
                  aria-label="Hold"
                  disabled={holdOne.isPending}
                  onClick={() => holdOne.mutate(row.id)}
                >
                  <PauseIcon fontSize="small" />
                </IconButton>
              </Tooltip>
            )}
          {canEdit && row.held_by !== null && (
            <Tooltip title={`Release the hold by ${row.held_by}: back in the queue`}>
              <IconButton
                size="small"
                aria-label="Release"
                disabled={releaseOne.isPending}
                onClick={() => releaseOne.mutate(row.id)}
              >
                <PlayArrowIcon fontSize="small" />
              </IconButton>
            </Tooltip>
          )}
          {canEdit && row.state === "held" && (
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
          {canEdit && (row.state === "failed" || row.state === "cancelled") && (
            <Tooltip
              title={
                row.cleared_at
                  ? `Cleared by ${row.cleared_by ?? "?"} ${fmtTime(row.cleared_at)}: bring back`
                  : "Clear from the list (kept; see Show cleared)"
              }
            >
              <IconButton
                size="small"
                aria-label={row.cleared_at ? "Unclear" : "Clear"}
                disabled={clear.isPending}
                onClick={() => clear.mutate({ ids: [row.id], cleared: !row.cleared_at })}
              >
                {row.cleared_at ? (
                  <UnarchiveIcon fontSize="small" />
                ) : (
                  <ArchiveIcon fontSize="small" />
                )}
              </IconButton>
            </Tooltip>
          )}
          {canEdit && row.state === "failed" && (
            <Tooltip title="Retry">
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
        <FormControlLabel
          control={
            <Switch
              checked={showCleared}
              onChange={(e) => setFilter("cleared", e.target.checked ? "1" : "")}
            />
          }
          label="Show cleared"
        />
        {canEdit && state === "failed" && clearable.length > 0 && (
          <Button
            variant="outlined"
            disabled={clear.isPending}
            onClick={() => clear.mutate({ ids: clearable.map((j) => j.id), cleared: true })}
          >
            Clear all {clearable.length}
          </Button>
        )}
        {selection && state === "active" && (
          <Button
            variant="contained"
            color="error"
            startIcon={<CancelIcon />}
            disabled={!ticked.length || cancelMany.isPending}
            onClick={() => setConfirmCancel(true)}
          >
            Cancel {ticked.length ? `${ticked.length} selected` : "selected"}
          </Button>
        )}
        {selection && state === "active" && holdable.length > 0 && (
          <Button
            variant="outlined"
            startIcon={<PauseIcon />}
            disabled={holdMany.isPending}
            onClick={() => holdMany.mutate(holdable.map((j) => j.id))}
          >
            Hold {holdable.length} selected
          </Button>
        )}
        {selection && state === "active" && releasable.length > 0 && (
          <Button
            variant="outlined"
            startIcon={<PlayArrowIcon />}
            disabled={releaseMany.isPending}
            onClick={() => releaseMany.mutate(releasable.map((j) => j.id))}
          >
            Release {releasable.length} selected
          </Button>
        )}
        {selection && state === "failed" && (
          <Button
            variant="contained"
            startIcon={<ReplayIcon />}
            disabled={!ticked.length || retry.isPending}
            onClick={() => retry.mutate(ticked)}
          >
            Retry {ticked.length ? `${ticked.length} selected` : "selected"}
          </Button>
        )}
        {selection && state === "failed" && (
          <Button
            variant="outlined"
            startIcon={<ArchiveIcon />}
            disabled={!ticked.length || clear.isPending}
            onClick={() => clear.mutate({ ids: ticked, cleared: true })}
          >
            Remove {ticked.length ? `${ticked.length} selected` : "selected"}
          </Button>
        )}
      </Box>
      {condorHeld.length > 0 && (
        <Alert
          severity="warning"
          sx={{ mb: 2 }}
          action={
            canEdit && (
              <Button
                color="inherit"
                size="small"
                disabled={retry.isPending}
                onClick={() => retry.mutate(condorHeld.map((j) => j.id))}
              >
                Retry all {condorHeld.length}
              </Button>
            )
          }
        >
          {plural(condorHeld.length, "job")} held by condor. Retrying removes them and queues them
          again; set <code>backend.condor.avoid_hosts</code> first if a node is to blame.
        </Alert>
      )}
      {personHeld.length > 0 && (
        <Alert
          severity="info"
          sx={{ mb: 2 }}
          action={
            canEdit && (
              <Button
                color="inherit"
                size="small"
                disabled={releaseMany.isPending}
                onClick={() => releaseMany.mutate(personHeld.map((j) => j.id))}
              >
                Release all {personHeld.length}
              </Button>
            )
          }
        >
          {plural(personHeld.length, "job")} held by a person. They won't run until released or
          retried.
        </Alert>
      )}
      <Dialog open={confirmCancel} onClose={() => setConfirmCancel(false)}>
        <DialogTitle>Cancel {plural(ticked.length, "job")}?</DialogTitle>
        <DialogContent>
          Running jobs are removed from condor and their work is lost. Jobs the scheduler starts by
          itself (characterise of a run with no sample, integrate of a confirmed run) are queued
          again on its next pass, with the current settings: mark the run to stop that.
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setConfirmCancel(false)}>Keep them</Button>
          <Button
            color="error"
            variant="contained"
            disabled={cancelMany.isPending}
            onClick={() => cancelMany.mutate(ticked)}
          >
            Cancel {plural(ticked.length, "job")}
          </Button>
        </DialogActions>
      </Dialog>
      <Menu
        anchorEl={queueMenu?.anchor}
        open={Boolean(queueMenu && queueJob?.queue_actions.length)}
        onClose={() => setQueueMenu(null)}
      >
        {queueJob?.queue_actions.map((action) => (
          <MenuItem
            key={action}
            onClick={() => {
              setQueueMenu(null);
              changeQueue.mutate({ id: queueJob.id, action });
            }}
          >
            {QUEUE_ACTIONS[action].label}
          </MenuItem>
        ))}
      </Menu>
      <ErrorAlert error={changeQueue.error} />
      <ErrorAlert
        error={
          cancel.error ??
          retry.error ??
          cancelMany.error ??
          holdOne.error ??
          releaseOne.error ??
          holdMany.error ??
          releaseMany.error
        }
      />
      <ErrorAlert error={jobs.error} title="Not refreshed:" />
      <DataTable
        rows={jobs.data ?? []}
        columns={columns}
        getRowId={(j) => j.id}
        loading={jobs.isPending}
        pageSize={300}
        selection={selection}
        noRows="No jobs."
        rowSx={(j) => (j.suspect ? SUSPECT_ROW_SX : j.cleared_at ? { opacity: 0.5 } : undefined)}
      />
    </>
  );
}
