import Alert from "@mui/material/Alert";
import Box from "@mui/material/Box";
import Chip from "@mui/material/Chip";
import MuiLink from "@mui/material/Link";
import Table from "@mui/material/Table";
import TableBody from "@mui/material/TableBody";
import TableCell from "@mui/material/TableCell";
import TableHead from "@mui/material/TableHead";
import TableRow from "@mui/material/TableRow";
import Typography from "@mui/material/Typography";
import { useEffect } from "react";
import { visitHref } from "../api/client";
import { useVisits } from "../api/queries";
import { Loaded, Muted, PageTitle } from "../components/common";
import { HeaderBar, WhoField } from "../components/HeaderBar";
import { ago } from "../format";
import { setSiteTitle } from "../title";

/** The server's front page when it serves several visits: each with what
 * needs attention, linking to its pages. */
export default function Visits() {
  const query = useVisits();
  useEffect(() => setSiteTitle("pal"), []);
  return (
    <>
      <HeaderBar>
        <Typography sx={{ fontWeight: 600 }}>pal</Typography>
        <Box sx={{ flexGrow: 1 }} />
        <WhoField />
      </HeaderBar>
      <Box component="main" sx={{ p: 2, maxWidth: 1200 }}>
        <PageTitle>Visits</PageTitle>
        <Loaded query={query}>
          {(data) => {
            const now = data.now;
            return (
              <>
                {data.unavailable.map((u) => (
                  <Alert key={u.config} severity="error" sx={{ mb: 2 }}>
                    <b>{u.config}</b> couldn't be loaded when the server started, so it isn't served
                    (a restart tries again): {u.error}
                  </Alert>
                ))}
                <Table size="small">
                  <TableHead>
                    <TableRow>
                      <TableCell>Visit</TableCell>
                      <TableCell>Dates</TableCell>
                      <TableCell align="right">Runs</TableCell>
                      <TableCell align="right">Pending</TableCell>
                      <TableCell align="right">Jobs queued</TableCell>
                      <TableCell align="right">Jobs active</TableCell>
                      <TableCell>Last activity</TableCell>
                      <TableCell />
                    </TableRow>
                  </TableHead>
                  <TableBody>
                    {data.visits.map((v) => (
                      <TableRow key={v.name} hover>
                        <TableCell>
                          <MuiLink href={visitHref(v.name)} sx={{ fontWeight: 600 }}>
                            {v.name}
                          </MuiLink>
                        </TableCell>
                        <TableCell>
                          {v.start || v.end ? (
                            `${v.start ?? "?"} – ${v.end ?? "?"}`
                          ) : (
                            <Muted>—</Muted>
                          )}
                        </TableCell>
                        <TableCell align="right">{v.runs}</TableCell>
                        <TableCell align="right">
                          {v.pending ? (
                            <MuiLink href={visitHref(v.name, "pending")}>{v.pending}</MuiLink>
                          ) : (
                            <Muted>0</Muted>
                          )}
                        </TableCell>
                        <TableCell align="right">{v.queued_jobs || <Muted>0</Muted>}</TableCell>
                        <TableCell align="right">{v.active_jobs || <Muted>0</Muted>}</TableCell>
                        <TableCell>{ago(v.last_activity, now) || <Muted>never</Muted>}</TableCell>
                        <TableCell sx={{ display: "flex", gap: 0.5, flexWrap: "wrap" }}>
                          {v.default && (
                            <Chip
                              size="small"
                              label="default"
                              title="The unprefixed /api, the DCServer API and old links go to this visit"
                            />
                          )}
                          {!v.watching && (
                            <Chip
                              size="small"
                              label="not watching"
                              title="Its data directories aren't scanned for new files (server.watch)"
                            />
                          )}
                          {v.runs_locked && (
                            <Chip
                              size="small"
                              label="runs locked"
                              title="Its runs' metadata can't be changed (server.runs_locked)"
                            />
                          )}
                          {(v.config_error || v.loop_error) && (
                            <Chip
                              size="small"
                              color="error"
                              label="error"
                              title={[v.config_error, v.loop_error].filter(Boolean).join("\n")}
                            />
                          )}
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
                <Typography variant="body2" color="text.secondary" sx={{ mt: 2 }}>
                  {data.active_jobs} backend job{data.active_jobs === 1 ? "" : "s"} active in all
                  visits
                  {data.max_in_flight != null && `, at most ${data.max_in_flight} at a time`}
                  {data.frontend_max_in_flight != null &&
                    `; ${data.active_frontend_jobs} frontend job${data.active_frontend_jobs === 1 ? "" : "s"}, at most ${data.frontend_max_in_flight}`}
                  .
                  {data.central.length > 0 &&
                    ` The ${data.central.join(" and ")} settings are the server's (visits file), for every visit.`}
                </Typography>
              </>
            );
          }}
        </Loaded>
      </Box>
    </>
  );
}
