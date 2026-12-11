import Alert from "@mui/material/Alert";
import { useCanEdit, useRunsLocked } from "../api/queries";
import { Link } from "./common";

/** Says the runs are locked (server.runs_locked), with a link to Settings,
 * or that this user can only view the visit. */
export function RunsLockedAlert({ what = "annotated" }: { what?: string }) {
  const locked = useRunsLocked();
  const canEdit = useCanEdit();
  if (!locked) return null;
  if (!canEdit) return <ViewOnlyAlert />;
  return (
    <Alert severity="info" sx={{ mb: 2 }}>
      The runs are locked, so they can't be {what}. Unlock them in{" "}
      <Link to="/config">Settings</Link> to change them.
    </Alert>
  );
}

/** You can look at this visit but not change it. */
export function ViewOnlyAlert() {
  return (
    <Alert severity="info" sx={{ mb: 2 }}>
      View only: you can look at this visit but not change it.
    </Alert>
  );
}
