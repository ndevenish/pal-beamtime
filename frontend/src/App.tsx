import CssBaseline from "@mui/material/CssBaseline";
import GlobalStyles from "@mui/material/GlobalStyles";
import { ThemeProvider } from "@mui/material/styles";
import Box from "@mui/material/Box";
import MuiLink from "@mui/material/Link";
import Typography from "@mui/material/Typography";
import type { ReactNode } from "react";
import { Navigate, Route, Routes } from "react-router";
import { visit, visitHref } from "./api/client";
import { useVisits } from "./api/queries";
import Layout from "./components/Layout";
import { NotifyProvider } from "./components/notify";
import DatasetDetail from "./pages/DatasetDetail";
import Datasets from "./pages/Datasets";
import ImageViewer from "./pages/ImageViewer";
import JobLog from "./pages/JobLog";
import Jobs from "./pages/Jobs";
import NotFound from "./pages/NotFound";
import Pending from "./pages/Pending";
import RunDetail from "./pages/RunDetail";
import Runs from "./pages/Runs";
import Stale from "./pages/Stale";
import Visits from "./pages/Visits";
import XesCalibration from "./pages/XesCalibration";
import Approaches from "./pages/config/Approaches";
import ConfigDatasets from "./pages/config/ConfigDatasets";
import ConfigLayout from "./pages/config/ConfigLayout";
import History from "./pages/config/History";
import Overview from "./pages/config/Overview";
import Ranges from "./pages/config/Ranges";
import Raw from "./pages/config/Raw";
import Samples from "./pages/config/Samples";
import { roseTheme, theme, usesRoseTheme } from "./theme";
import { useWho } from "./who";

export default function App() {
  const { who } = useWho();
  return (
    <ThemeProvider theme={usesRoseTheme(who) ? roseTheme : theme}>
      <CssBaseline />
      {/* Set on <body> while a config check is waiting for the server */}
      <GlobalStyles
        styles={{ "body.pal-busy, body.pal-busy *": { cursor: "progress !important" } }}
      />
      <NotifyProvider>
        {visit === null ? (
          <Visits />
        ) : (
          <VisitGate visit={visit}>
            <VisitRoutes />
          </VisitGate>
        )}
      </NotifyProvider>
    </ThemeProvider>
  );
}

/** A visit's pages, under its name (main.tsx's basename). */
function VisitRoutes() {
  return (
    <Routes>
      {/* Full window, without the app bar */}
      <Route path="runs/:run/images/:frame?" element={<ImageViewer />} />
      <Route element={<Layout />}>
        <Route index element={<Runs />} />
        <Route path="runs/:run" element={<RunDetail />} />
        <Route path="pending" element={<Pending />} />
        <Route path="datasets" element={<Datasets />} />
        <Route path="datasets/:name" element={<DatasetDetail />} />
        <Route path="stale" element={<Stale />} />
        <Route path="jobs" element={<Jobs />} />
        <Route path="xes" element={<XesCalibration />} />
        {/* A job's page is its log */}
        <Route path="jobs/:id" element={<Navigate to="log" replace />} />
        <Route path="jobs/:id/log" element={<JobLog />} />
        <Route path="config" element={<ConfigLayout />}>
          <Route index element={<Overview />} />
          <Route path="samples" element={<Samples />} />
          <Route path="datasets" element={<ConfigDatasets />} />
          <Route path="ranges/:kind" element={<Ranges />} />
          <Route path="approaches" element={<Approaches />} />
          <Route path="raw" element={<Raw />} />
          <Route path="history" element={<History />} />
        </Route>
        <Route path="*" element={<NotFound />} />
      </Route>
    </Routes>
  );
}

/** The visit's pages, unless the server has no such visit (an old or
 * mistyped link): then say so, and list those it has. */
function VisitGate({ visit, children }: { visit: string; children: ReactNode }) {
  const visits = useVisits();
  if (!visits.data || visits.data.visits.some((v) => v.name === visit)) return children;
  return (
    <Box sx={{ p: 2 }}>
      <Typography variant="h1" gutterBottom>
        No visit called {visit}
      </Typography>
      <Typography gutterBottom>This server has:</Typography>
      <Box component="ul">
        {visits.data.visits.map((v) => (
          <li key={v.name}>
            <MuiLink href={visitHref(v.name)}>{v.name}</MuiLink>
          </li>
        ))}
      </Box>
    </Box>
  );
}
