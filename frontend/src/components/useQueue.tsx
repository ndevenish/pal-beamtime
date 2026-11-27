import Table from "@mui/material/Table";
import TableBody from "@mui/material/TableBody";
import TableCell from "@mui/material/TableCell";
import TableRow from "@mui/material/TableRow";
import Typography from "@mui/material/Typography";
import Dialog from "@mui/material/Dialog";
import DialogActions from "@mui/material/DialogActions";
import DialogContent from "@mui/material/DialogContent";
import DialogTitle from "@mui/material/DialogTitle";
import Button from "@mui/material/Button";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { call, client, type Outcome } from "../api/client";
import { useWho } from "../who";
import { Link, TargetLink } from "./common";

/**
 * Queue jobs (`resubmit`: with current inputs, and with `force` even if done
 * with them; `reprocess`: only the stale ones) and show what happened to each target in a dialog.
 */
export function useQueue() {
  const { who } = useWho();
  const queryClient = useQueryClient();
  const [outcome, setOutcome] = useState<Outcome>();
  const mutation = useMutation({
    mutationFn: ({
      kind,
      stage,
      targets,
      runs,
      force = false,
    }: {
      kind: "resubmit" | "reprocess";
      stage: string;
      targets?: string[];
      /** resubmit only: a run list such as 1-5,8 */
      runs?: string;
      /** resubmit only: also targets already done with their current inputs */
      force?: boolean;
    }) =>
      call(
        kind === "resubmit"
          ? client.POST("/api/resubmit", {
              body: { stage, targets: targets ?? [], runs: runs ?? null, force, who },
            })
          : client.POST("/api/reprocess", { body: { stage, targets: targets ?? null, who } }),
      ),
    onSuccess: (r) => {
      setOutcome(r);
      queryClient.invalidateQueries();
    },
  });
  const dialog = (
    <Dialog open={!!outcome} onClose={() => setOutcome(undefined)} maxWidth="md">
      <DialogTitle>Queued {outcome?.stage} jobs</DialogTitle>
      <DialogContent>
        {outcome && Object.keys(outcome.outcome).length ? (
          <Table>
            <TableBody>
              {Object.entries(outcome.outcome).map(([target, result]) => (
                <TableRow key={target}>
                  <TableCell>
                    <TargetLink target={target} />
                  </TableCell>
                  <TableCell>{result}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        ) : (
          <Typography color="text.secondary">Nothing to do.</Typography>
        )}
      </DialogContent>
      <DialogActions>
        <Link to="/jobs?state=active" onClick={() => setOutcome(undefined)} sx={{ mr: 2 }}>
          Active jobs
        </Link>
        <Button onClick={() => setOutcome(undefined)}>Close</Button>
      </DialogActions>
    </Dialog>
  );
  return { queue: mutation.mutate, pending: mutation.isPending, error: mutation.error, dialog };
}
