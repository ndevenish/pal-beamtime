import FormControlLabel from "@mui/material/FormControlLabel";
import Switch from "@mui/material/Switch";
import Table from "@mui/material/Table";
import TableBody from "@mui/material/TableBody";
import TableCell from "@mui/material/TableCell";
import TableHead from "@mui/material/TableHead";
import TableRow from "@mui/material/TableRow";
import Typography from "@mui/material/Typography";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { call, client } from "../../api/client";
import { useCanEdit, useConfigOverview } from "../../api/queries";
import { useSampleDisplays } from "../../api/samples";
import {
  ErrorAlert,
  JobText,
  Link,
  Loaded,
  Muted,
  PageTitle,
  SectionTitle,
  StateChip,
} from "../../components/common";
import { useNotify } from "../../components/notify";
import { fmtTime } from "../../format";
import { useWho } from "../../who";

/** File watching (server.watch): off once the visit is over, so the data
 * directories aren't scanned any more. Saved straight away, like a note. */
function WatchSwitch({ watching }: { watching: boolean }) {
  const canEdit = useCanEdit();
  const { who } = useWho();
  const notify = useNotify();
  const queryClient = useQueryClient();
  const mutation = useMutation({
    mutationFn: (watch: boolean) =>
      call(client.POST("/api/config/watch", { body: { watch, who } })),
    onSuccess: (_, watch) => {
      notify(watch ? "Watching for new files" : "Stopped watching for new files");
      queryClient.invalidateQueries();
    },
  });
  return (
    <>
      <FormControlLabel
        control={
          <Switch
            checked={watching}
            disabled={mutation.isPending || !canEdit}
            onChange={(e) => mutation.mutate(e.target.checked)}
          />
        }
        label={watching ? "On" : "Off"}
        title={
          watching
            ? "Turn off once the visit is over: no new runs are looked for, but processing goes on"
            : "Scan the data directories for new and growing files again"
        }
      />
      <ErrorAlert error={mutation.error} title="Not saved." />
    </>
  );
}

/** Runs locked (server.runs_locked): their metadata can't be changed any
 * more. Saved straight away, like a note. */
function RunsLockedSwitch({ locked }: { locked: boolean }) {
  const canEdit = useCanEdit();
  const { who } = useWho();
  const notify = useNotify();
  const queryClient = useQueryClient();
  const mutation = useMutation({
    mutationFn: (locked: boolean) =>
      call(client.POST("/api/config/runs-locked", { body: { locked, who } })),
    onSuccess: (_, locked) => {
      notify(locked ? "Runs locked" : "Runs unlocked");
      queryClient.invalidateQueries();
    },
  });
  return (
    <>
      <FormControlLabel
        control={
          <Switch
            checked={locked}
            disabled={mutation.isPending || !canEdit}
            onChange={(e) => mutation.mutate(e.target.checked)}
          />
        }
        label={locked ? "Locked" : "Unlocked"}
        title={
          locked
            ? "Let the runs be annotated, marked and confirmed again"
            : "Lock once the runs are settled: no annotating, marking or (un)confirming, and no auto-annotation. Processing goes on."
        }
      />
      <ErrorAlert error={mutation.error} title="Not saved." />
    </>
  );
}

export default function Overview() {
  const config = useConfigOverview();
  const { samples, sampleLabel } = useSampleDisplays();
  return (
    <Loaded query={config}>
      {(c) => {
        const f = c.features;
        return (
          <>
            <PageTitle
              sub={`Loaded from ${c.source ?? "?"}. Edit it with the pages above, or by hand: hand edits are picked up automatically, and a broken edit keeps the previous config and shows an error banner.`}
            >
              Configuration
            </PageTitle>
            <SectionTitle>Checks</SectionTitle>
            {c.warnings.length ? (
              <ul>
                {c.warnings.map((w) => (
                  <li key={w}>{w}</li>
                ))}
              </ul>
            ) : (
              <Typography>No problems found.</Typography>
            )}
            <SectionTitle>Detectors</SectionTitle>
            <Table>
              <TableHead>
                <TableRow>
                  <TableCell>Name</TableCell>
                  <TableCell>Directory</TableCell>
                  <TableCell>Files</TableCell>
                  <TableCell>Kind</TableCell>
                  <TableCell>Role</TableCell>
                </TableRow>
              </TableHead>
              <TableBody>
                {c.detectors.map((d) => (
                  <TableRow key={d.name}>
                    <TableCell>{d.name}</TableCell>
                    <TableCell>
                      {d.path}
                      {!d.exists && (
                        <Typography component="span" color="error" sx={{ fontSize: "inherit" }}>
                          {" "}
                          · not found
                        </Typography>
                      )}
                    </TableCell>
                    <TableCell>
                      <code>{d.glob}</code>
                    </TableCell>
                    <TableCell>{d.kind}</TableCell>
                    <TableCell>{d.role === "process" ? "processed" : "tracked only"}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
            <SectionTitle>Features</SectionTitle>
            <Table sx={{ width: "auto" }}>
              <TableBody>
                {[
                  ["Watch for new files", <WatchSwitch key="watch" watching={f.watching} />],
                  ["Runs locked", <RunsLockedSwitch key="locked" locked={f.runs_locked} />],
                  [
                    "Backend",
                    f.central.includes("backend")
                      ? `${f.backend} (max ${f.max_in_flight} in flight with all the visits; set in the server's visits file)`
                      : `${f.backend} (max ${f.max_in_flight} in flight` +
                        (f.shared_max_in_flight != null
                          ? `, ${f.shared_max_in_flight} with the other visits`
                          : "") +
                        ")",
                  ],
                  [
                    "Frontend jobs",
                    f.central.includes("frontend")
                      ? `max ${f.frontend_max_in_flight} at a time with all the visits; set in the server's visits file`
                      : `max ${f.frontend_max_in_flight} at a time`,
                  ],
                  ["DCServer-compatible API", f.dcserver_api ? "on at /dcserver/" : "off"],
                  ["RabbitMQ notifications", f.rabbitmq ? "on" : "off"],
                  ["ssx-live results files", f.hitfind_results ?? "off"],
                  ["NeXus generation", f.nexus ?? "off"],
                  ["Characterise", c.characterise.enabled ? "on" : "off"],
                ].map(([k, v]) => (
                  <TableRow key={String(k)}>
                    <TableCell>{k}</TableCell>
                    <TableCell>{v}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
            <SectionTitle>Approaches</SectionTitle>
            <Table>
              <TableHead>
                <TableRow>
                  <TableCell>Stage</TableCell>
                  <TableCell>Name</TableCell>
                  <TableCell>Fingerprint</TableCell>
                  <TableCell />
                </TableRow>
              </TableHead>
              <TableBody>
                {c.approaches.map((a) => (
                  <TableRow key={`${a.stage}/${a.name}`}>
                    <TableCell>{a.stage}</TableCell>
                    <TableCell>{a.name}</TableCell>
                    <TableCell>
                      <Muted>{a.fingerprint}</Muted>
                    </TableCell>
                    <TableCell>{a.current && <StateChip state="current" />}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
            <SectionTitle>Samples</SectionTitle>
            <Table>
              <TableHead>
                <TableRow>
                  <TableCell>Name</TableCell>
                  <TableCell>Space group</TableCell>
                  <TableCell>Cell</TableCell>
                  <TableCell>PDB</TableCell>
                </TableRow>
              </TableHead>
              <TableBody>
                {c.samples.map((s) => (
                  <TableRow key={s.key}>
                    <TableCell>{sampleLabel(s.key, s.name)}</TableCell>
                    <TableCell>{samples.get(s.key)?.space_group ?? s.space_group}</TableCell>
                    <TableCell>{s.unit_cell.join(", ")}</TableCell>
                    <TableCell>
                      <Muted>{s.pdb ?? ""}</Muted>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
            <SectionTitle>Recent edits</SectionTitle>
            {c.edits.length ? (
              <>
                <Table>
                  <TableBody>
                    {c.edits.map((e) => (
                      <TableRow key={e.id}>
                        <TableCell>
                          <Muted>{fmtTime(e.at)}</Muted>
                        </TableCell>
                        <TableCell>{e.who}</TableCell>
                        <TableCell>
                          <JobText text={e.message} />
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
                <Typography sx={{ mt: 1 }}>
                  <Link to="/config/history">All edits</Link>
                </Typography>
              </>
            ) : (
              <Muted>None made through this UI.</Muted>
            )}
          </>
        );
      }}
    </Loaded>
  );
}
