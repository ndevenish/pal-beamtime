import Table from "@mui/material/Table";
import TableBody from "@mui/material/TableBody";
import TableCell from "@mui/material/TableCell";
import TableHead from "@mui/material/TableHead";
import TableRow from "@mui/material/TableRow";
import Typography from "@mui/material/Typography";
import { useConfigOverview } from "../../api/queries";
import { useSampleDisplays } from "../../api/samples";
import {
  JobText,
  Link,
  Loaded,
  Muted,
  PageTitle,
  SectionTitle,
  StateChip,
} from "../../components/common";
import { fmtTime } from "../../format";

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
                  ["Backend", `${f.backend} (max ${f.max_in_flight} in flight)`],
                  ["DCServer-compatible API", f.dcserver_api ? "on at /dcserver/" : "off"],
                  ["RabbitMQ notifications", f.rabbitmq ? "on" : "off"],
                  ["ssx-live results files", f.hitfind_results ?? "off"],
                  ["NeXus generation", f.nexus ?? "off"],
                  ["Characterise", c.characterise.enabled ? "on" : "off"],
                ].map(([k, v]) => (
                  <TableRow key={k}>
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
