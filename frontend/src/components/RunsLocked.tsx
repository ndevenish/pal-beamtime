import Alert from "@mui/material/Alert";
import { useRunsLocked } from "../api/queries";
import { Link } from "./common";

/** Says the runs are locked (server.runs_locked), with a link to Settings. */
export function RunsLockedAlert({ what = "annotated" }: { what?: string }) {
  if (!useRunsLocked()) return null;
  return (
    <Alert severity="info" sx={{ mb: 2 }}>
      The runs are locked, so they can't be {what}. Unlock them in{" "}
      <Link to="/config">Settings</Link> to change them.
    </Alert>
  );
}
