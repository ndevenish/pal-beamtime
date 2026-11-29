import Table from "@mui/material/Table";
import TableBody from "@mui/material/TableBody";
import TableCell from "@mui/material/TableCell";
import TableHead from "@mui/material/TableHead";
import TableRow from "@mui/material/TableRow";
import type { Job } from "../api/client";
import { fmtTime } from "../format";
import { DatasetLinks, JobIdLink, JobStateChip, LogLink, Muted, SUSPECT_ROW_SX } from "./common";

/** A short list of jobs for one target. */
export function JobTable({ jobs, showStats = false }: { jobs: Job[]; showStats?: boolean }) {
  return (
    <Table>
      <TableHead>
        <TableRow>
          <TableCell>Job</TableCell>
          <TableCell>State</TableCell>
          <TableCell>Approach</TableCell>
          <TableCell>Wanted by</TableCell>
          <TableCell>Created</TableCell>
          <TableCell>Finished</TableCell>
          {showStats && <TableCell>Stats</TableCell>}
          <TableCell>Message</TableCell>
          <TableCell />
        </TableRow>
      </TableHead>
      <TableBody>
        {jobs.map((j) => (
          <TableRow key={j.id} sx={j.suspect ? SUSPECT_ROW_SX : undefined}>
            <TableCell>
              <JobIdLink jobId={j.id} />
            </TableCell>
            <TableCell>
              <JobStateChip job={j} />
            </TableCell>
            <TableCell>{j.approach}</TableCell>
            <TableCell>
              <DatasetLinks names={j.demanded_by} />
            </TableCell>
            <TableCell>{fmtTime(j.created_at)}</TableCell>
            <TableCell>{fmtTime(j.finished_at)}</TableCell>
            {showStats && (
              <TableCell sx={{ fontFamily: "monospace", fontSize: 12, maxWidth: 420 }}>
                <Muted>{j.stats ? JSON.stringify(j.stats) : ""}</Muted>
              </TableCell>
            )}
            <TableCell>
              <Muted>{j.message ?? ""}</Muted>
            </TableCell>
            <TableCell>
              <LogLink jobId={j.id} />
            </TableCell>
          </TableRow>
        ))}
        {!jobs.length && (
          <TableRow>
            <TableCell colSpan={showStats ? 9 : 8}>
              <Muted>None</Muted>
            </TableCell>
          </TableRow>
        )}
      </TableBody>
    </Table>
  );
}
