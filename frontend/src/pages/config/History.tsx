import Table from "@mui/material/Table";
import TableBody from "@mui/material/TableBody";
import TableCell from "@mui/material/TableCell";
import TableHead from "@mui/material/TableHead";
import TableRow from "@mui/material/TableRow";
import { useQuery } from "@tanstack/react-query";
import { call, client } from "../../api/client";
import { JobText, Loaded, Muted, PageTitle } from "../../components/common";
import { Diff } from "../../components/configEdit";
import { fmtTime } from "../../format";

export default function History() {
  const edits = useQuery({
    queryKey: ["config", "history"],
    queryFn: () => call(client.GET("/api/config/history")),
  });
  return (
    <>
      <PageTitle
        sub={
          <>
            Edits saved through this UI. Hand edits to the file are not listed (use git for those).
            The file before each edit is kept in <code>.pal-config-history/</code> next to it.
          </>
        }
      >
        Config edits
      </PageTitle>
      <Loaded query={edits}>
        {(list) => (
          <Table>
            <TableHead>
              <TableRow>
                <TableCell>When</TableCell>
                <TableCell>Who</TableCell>
                <TableCell>What</TableCell>
                <TableCell />
              </TableRow>
            </TableHead>
            <TableBody>
              {list.map((e) => (
                <TableRow key={e.id}>
                  <TableCell sx={{ whiteSpace: "nowrap" }}>{fmtTime(e.at)}</TableCell>
                  <TableCell>{e.who}</TableCell>
                  <TableCell>
                    <JobText text={e.message} />
                  </TableCell>
                  <TableCell sx={{ width: "50%" }}>
                    <details>
                      <summary>
                        <Muted>diff</Muted>
                      </summary>
                      <Diff lines={(e.diff ?? "").split("\n")} />
                    </details>
                  </TableCell>
                </TableRow>
              ))}
              {!list.length && (
                <TableRow>
                  <TableCell colSpan={4}>
                    <Muted>No edits yet.</Muted>
                  </TableCell>
                </TableRow>
              )}
            </TableBody>
          </Table>
        )}
      </Loaded>
    </>
  );
}
