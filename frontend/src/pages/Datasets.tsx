import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import Paper from "@mui/material/Paper";
import Table from "@mui/material/Table";
import TableBody from "@mui/material/TableBody";
import TableCell from "@mui/material/TableCell";
import TableHead from "@mui/material/TableHead";
import TableRow from "@mui/material/TableRow";
import Typography from "@mui/material/Typography";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { call, client, type Schemas } from "../api/client";
import {
  ErrorAlert,
  Link,
  Loaded,
  LogLink,
  Muted,
  PageTitle,
  StateChip,
} from "../components/common";
import { useNotify } from "../components/notify";
import { fixed, fmtTime } from "../format";
import { useWho } from "../who";

type Dataset = Schemas["DatasetOut"];

function Products({ d }: { d: Dataset }) {
  return (
    <Box sx={{ overflowX: "auto" }}>
      <Table>
        <TableHead>
          <TableRow>
            <TableCell>Product</TableCell>
            <TableCell align="right">d_min</TableCell>
            <TableCell align="right">Completeness</TableCell>
            <TableCell align="right">Multiplicity</TableCell>
            <TableCell align="right">CC½</TableCell>
            <TableCell>MTZ</TableCell>
            <TableCell>Downstream</TableCell>
            <TableCell align="right">R-work</TableCell>
            <TableCell align="right">R-free</TableCell>
          </TableRow>
        </TableHead>
        <TableBody>
          {d.products.map((p) => {
            const st = p.stats;
            const ds = p.downstream;
            const dstats = ds.latest_job?.stats ?? {};
            return (
              <TableRow key={p.label}>
                <TableCell>{p.label}</TableCell>
                <TableCell align="right">{String(st.d_min ?? "")}</TableCell>
                <TableCell align="right">{fixed(st.completeness, 1)}</TableCell>
                <TableCell align="right">{fixed(st.multiplicity, 1)}</TableCell>
                <TableCell align="right">{fixed(st.cc_one_half, 3)}</TableCell>
                <TableCell>
                  <Muted>{p.path}</Muted>
                </TableCell>
                <TableCell>
                  <StateChip state={ds.status} /> <Muted>{ds.detail}</Muted>
                  {ds.latest_job && (
                    <>
                      {" "}
                      <LogLink jobId={ds.latest_job.id} />
                    </>
                  )}
                </TableCell>
                <TableCell align="right">{String(dstats.r_work ?? "")}</TableCell>
                <TableCell align="right">{String(dstats.r_free ?? "")}</TableCell>
              </TableRow>
            );
          })}
        </TableBody>
      </Table>
    </Box>
  );
}

function DatasetCard({ d, onReduce }: { d: Dataset; onReduce: () => void }) {
  const missing = Object.entries(d.missing);
  return (
    <Paper variant="outlined" sx={{ p: 2, mb: 2 }}>
      <Box sx={{ display: "flex", gap: 1, alignItems: "center", flexWrap: "wrap" }}>
        <Typography variant="h2">{d.name}</Typography>
        {d.complete ? (
          <StateChip state="complete" />
        ) : d.members.length ? (
          <StateChip state="incomplete" />
        ) : (
          <StateChip state="" label="no runs" />
        )}
        <StateChip state={d.reduce.status} label={`reduce: ${d.reduce.status}`} />
        <Muted>{d.reduce.detail}</Muted>
        <Box sx={{ flexGrow: 1 }} />
        {d.complete && (
          <Button variant="outlined" onClick={onReduce}>
            Reduce now
          </Button>
        )}
      </Box>
      <Typography color="text.secondary" sx={{ my: 1 }}>
        Rule:{" "}
        {Object.entries(d.rule)
          .map(([k, v]) => `${k} ${Array.isArray(v) ? v.join(", ") : v}`)
          .join(" · ")}{" "}
        · {d.members.length} runs
        {missing.length > 0 && ` · ${missing.length} not complete`}
      </Typography>
      {missing.length > 0 && (
        <details>
          <summary>Incomplete runs</summary>
          <Box component="ul" sx={{ mt: 0.5 }}>
            {missing.map(([run, why]) => (
              <li key={run}>
                <Link to={`/runs/${run}`}>{run}</Link>: {why}
              </li>
            ))}
          </Box>
        </details>
      )}
      {d.latest_done && d.products.length > 0 && (
        <>
          <Typography variant="h3" sx={{ mt: 2, mb: 1 }}>
            Products of job {d.latest_done.id}{" "}
            <Muted>
              ({d.latest_done.approach}, {fmtTime(d.latest_done.finished_at)})
            </Muted>
          </Typography>
          <Products d={d} />
        </>
      )}
      {d.reduce_jobs.length > 0 && (
        <details style={{ marginTop: 12 }}>
          <summary>Recent reduce jobs</summary>
          <Table>
            <TableBody>
              {d.reduce_jobs.map((j) => {
                const runs = j.inputs.integrate_jobs;
                return (
                  <TableRow key={j.id}>
                    <TableCell>{j.id}</TableCell>
                    <TableCell>
                      <StateChip state={j.state} />
                    </TableCell>
                    <TableCell>{j.approach}</TableCell>
                    <TableCell>{Array.isArray(runs) ? `${runs.length} runs` : ""}</TableCell>
                    <TableCell>{fmtTime(j.created_at)}</TableCell>
                    <TableCell>
                      <Muted>{j.message ?? ""}</Muted>
                    </TableCell>
                    <TableCell>
                      <LogLink jobId={j.id} />
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </details>
      )}
    </Paper>
  );
}

export default function Datasets() {
  const datasets = useQuery({
    queryKey: ["datasets"],
    queryFn: () => call(client.GET("/api/datasets")),
    refetchInterval: 10000,
  });
  const { who } = useWho();
  const notify = useNotify();
  const queryClient = useQueryClient();
  const reduce = useMutation({
    mutationFn: (name: string) =>
      call(
        client.POST("/api/datasets/{name}/reduce", {
          params: { path: { name } },
          body: { who },
        }),
      ),
    onSuccess: (r) => {
      notify(
        Object.entries(r.outcome)
          .map(([t, o]) => `${t}: ${o}`)
          .join("; ") || "Nothing to do",
      );
      queryClient.invalidateQueries();
    },
  });
  return (
    <>
      <PageTitle sub="A dataset is reduced automatically once every confirmed run it contains has a current integrate result. Datasets are defined in the config.">
        Datasets
      </PageTitle>
      <ErrorAlert error={reduce.error} />
      <Loaded query={datasets}>
        {(list) =>
          list.length ? (
            list.map((d) => (
              <DatasetCard key={d.name} d={d} onReduce={() => reduce.mutate(d.name)} />
            ))
          ) : (
            <Typography color="text.secondary">
              No datasets defined. <Link to="/config/datasets">Add one</Link>.
            </Typography>
          )
        }
      </Loaded>
    </>
  );
}
