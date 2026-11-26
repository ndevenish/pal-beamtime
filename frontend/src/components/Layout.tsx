import AppBar from "@mui/material/AppBar";
import Alert from "@mui/material/Alert";
import Badge from "@mui/material/Badge";
import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import TextField from "@mui/material/TextField";
import Toolbar from "@mui/material/Toolbar";
import Typography from "@mui/material/Typography";
import { useEffect } from "react";
import { NavLink, Outlet } from "react-router";
import { isOutdated, useLiveUpdates, useStatus } from "../api/queries";
import { ago } from "../format";
import { useWho } from "../who";

const NAV = [
  { to: "/", label: "Runs", end: true },
  { to: "/pending", label: "Pending" },
  { to: "/datasets", label: "Datasets" },
  { to: "/stale", label: "Stale" },
  { to: "/jobs", label: "Jobs" },
  { to: "/config", label: "Config" },
];

function WhoField() {
  const { who, setWho } = useWho();
  // Uncontrolled, so typing doesn't save on every key; remounted when the name changes elsewhere
  return (
    <TextField
      key={who}
      label="Your name"
      defaultValue={who}
      onBlur={(e) => setWho(e.target.value)}
      onKeyDown={(e) => e.key === "Enter" && setWho((e.target as HTMLInputElement).value)}
      placeholder="recorded with changes"
      title="Recorded with every change you make"
      sx={{ width: 180 }}
      slotProps={{ inputLabel: { shrink: true } }}
    />
  );
}

export default function Layout() {
  const live = useLiveUpdates();
  const status = useStatus();
  const s = status.data;
  const v = live.data;
  useEffect(() => {
    document.title = s ? `pal · ${s.visit}` : "pal";
  }, [s]);
  return (
    <>
      <AppBar
        position="sticky"
        color="default"
        elevation={0}
        sx={{ borderBottom: 1, borderColor: "divider" }}
      >
        <Toolbar variant="dense" sx={{ gap: 2, flexWrap: "wrap", py: 1 }}>
          <Typography sx={{ fontWeight: 600 }}>pal · {s?.visit ?? "…"}</Typography>
          <Box component="nav" sx={{ display: "flex", gap: 0.5, flexWrap: "wrap" }}>
            {NAV.map((item) => (
              <Button
                key={item.to}
                component={NavLink}
                to={item.to}
                end={item.end}
                color="inherit"
                sx={{
                  color: "text.secondary",
                  "&.active": { color: "text.primary", bgcolor: "action.selected" },
                }}
              >
                {item.label === "Pending" && s?.pending ? (
                  <Badge
                    badgeContent={s.pending}
                    color="warning"
                    sx={{ mr: 1.5, "& .MuiBadge-badge": { right: -12 } }}
                  >
                    Pending
                  </Badge>
                ) : (
                  item.label
                )}
              </Button>
            ))}
          </Box>
          <Box sx={{ flexGrow: 1 }} />
          <WhoField />
          {s && (
            <Typography variant="body2" color="text.secondary" sx={{ whiteSpace: "nowrap" }}>
              backend: {s.backend} · {s.active_jobs} active · scan{" "}
              {ago(v?.last_scan, v?.now) || "not yet"}
            </Typography>
          )}
        </Toolbar>
      </AppBar>
      <Box component="main" sx={{ p: 2, pb: 8, maxWidth: 1600 }}>
        {live.isError && (
          <Alert severity="error" sx={{ mb: 2 }}>
            Can't reach the pal server, so this page isn't updating: {String(live.error)}
          </Alert>
        )}
        {isOutdated(v?.build) && (
          <Alert
            severity="info"
            sx={{ mb: 2 }}
            action={
              <Button color="inherit" size="small" onClick={() => window.location.reload()}>
                Reload
              </Button>
            }
          >
            pal's web interface has been updated. Reload to use the new version.
          </Alert>
        )}
        {[s?.config_error, s?.loop_error].filter(Boolean).map((msg) => (
          <Alert key={msg} severity="error" sx={{ mb: 2 }}>
            {msg}
          </Alert>
        ))}
        <Outlet />
      </Box>
    </>
  );
}
