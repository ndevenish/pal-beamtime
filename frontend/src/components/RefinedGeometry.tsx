import Box from "@mui/material/Box";
import Paper from "@mui/material/Paper";
import Table from "@mui/material/Table";
import TableBody from "@mui/material/TableBody";
import TableCell from "@mui/material/TableCell";
import TableHead from "@mui/material/TableHead";
import TableRow from "@mui/material/TableRow";
import TextField from "@mui/material/TextField";
import Typography from "@mui/material/Typography";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { call, client, type Schemas } from "../api/client";
import { ErrorAlert, SectionTitle } from "./common";
import { CheckButton, useConfigEdit } from "./configEdit";

export function RefinedGeometry({ jobId }: { jobId: number }) {
  const query = useQuery({
    queryKey: ["job-geometry", jobId],
    queryFn: () =>
      call(client.GET("/api/jobs/{job_id}/geometry", { params: { path: { job_id: jobId } } })),
  });
  if (query.error)
    return <ErrorAlert error={query.error} title="Could not read refined geometry" />;
  return query.data && <Comparison key={jobId} geometry={query.data} jobId={jobId} />;
}

function Comparison({ geometry, jobId }: { geometry: Schemas["JobGeometry"]; jobId: number }) {
  const [start, setStart] = useState(String(geometry.run));
  const [end, setEnd] = useState("");
  const edit = useConfigEdit();
  const { current, refined } = geometry;
  const rows = [
    ["Detector distance (mm)", current?.distance, refined.distance],
    ["Beam centre, fast (px)", current?.beam_centre_fast, refined.beam_centre_fast],
    ["Beam centre, slow (px)", current?.beam_centre_slow, refined.beam_centre_slow],
    ["Detector tilt from beam (°)", current?.tilt_deg, refined.tilt_deg],
  ] as const;
  return (
    <Paper variant="outlined" sx={{ p: 2, mb: 2 }}>
      <SectionTitle>Refined geometry</SectionTitle>
      <Typography variant="body2" sx={{ overflowWrap: "anywhere" }}>
        Current: {geometry.current_path ?? "No reference geometry configured"}
        <br />
        Refined: {geometry.refined_path}
      </Typography>
      <Table size="small" aria-label="Detector geometry comparison">
        <TableHead>
          <TableRow>
            <TableCell>Measurement</TableCell>
            <TableCell align="right">Current</TableCell>
            <TableCell align="right">Refined</TableCell>
            <TableCell align="right">Difference (refined − current)</TableCell>
          </TableRow>
        </TableHead>
        <TableBody>
          {rows.map(([label, before, after]) => (
            <TableRow key={label}>
              <TableCell component="th" scope="row">
                {label}
              </TableCell>
              <TableCell align="right">{before?.toFixed(3) ?? "—"}</TableCell>
              <TableCell align="right">{after.toFixed(3)}</TableCell>
              <TableCell align="right">
                {before == null
                  ? "—"
                  : (after - before).toLocaleString(undefined, {
                      signDisplay: "exceptZero",
                      minimumFractionDigits: 3,
                      maximumFractionDigits: 3,
                    })}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
      <Typography variant="body2" sx={{ mt: 2 }}>
        Apply to a run range. Overlapping geometry ranges will be cut back.
      </Typography>
      <Box
        component="form"
        onSubmit={(event) => {
          event.preventDefault();
          edit.check(() =>
            call(
              client.POST("/api/geometry/jobs/{job_id}/apply/preview", {
                params: { path: { job_id: jobId } },
                body: {
                  base_hash: geometry.base_hash,
                  start: Number(start),
                  end: end ? Number(end) : null,
                },
              }),
            ),
          );
        }}
        sx={{ display: "flex", gap: 1, flexWrap: "wrap", alignItems: "flex-start", mt: 1 }}
      >
        <TextField
          label="From run"
          required
          value={start}
          onChange={(e) => setStart(e.target.value)}
          slotProps={{ htmlInput: { inputMode: "numeric", pattern: "[0-9]+" } }}
          sx={{ width: 120 }}
        />
        <TextField
          label="To run"
          helperText="Blank for onwards"
          value={end}
          onChange={(e) => setEnd(e.target.value)}
          slotProps={{ htmlInput: { inputMode: "numeric", pattern: "[0-9]*" } }}
          sx={{ width: 150 }}
        />
        <CheckButton checking={edit.checking} />
      </Box>
      <ErrorAlert error={edit.error} title="Geometry was not applied" />
      {edit.dialog}
    </Paper>
  );
}
