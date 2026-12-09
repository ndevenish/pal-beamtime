import ArrowDropDownIcon from "@mui/icons-material/ArrowDropDown";
import SettingsIcon from "@mui/icons-material/SettingsOutlined";
import AppBar from "@mui/material/AppBar";
import Alert from "@mui/material/Alert";
import Badge from "@mui/material/Badge";
import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import Divider from "@mui/material/Divider";
import IconButton from "@mui/material/IconButton";
import Menu from "@mui/material/Menu";
import MenuItem from "@mui/material/MenuItem";
import TextField from "@mui/material/TextField";
import Toolbar from "@mui/material/Toolbar";
import Tooltip from "@mui/material/Tooltip";
import Typography from "@mui/material/Typography";
import { useEffect, useState } from "react";
import { NavLink, Outlet, useLocation } from "react-router";
import { visit, visitHref } from "../api/client";
import {
  isOutdated,
  ownBuild,
  ownCommit,
  useLiveUpdates,
  useStatus,
  useVisits,
} from "../api/queries";
import { ago } from "../format";
import { usesRoseTheme } from "../theme";
import { setSiteTitle } from "../title";
import { useWho } from "../who";
import Birthday from "./Birthday";
import { NotificationBell } from "./Notifications";
import logo from "../assets/Marv.png";

const NAV = [
  { to: "/", label: "Runs", end: true },
  { to: "/pending", label: "Pending" },
  { to: "/datasets", label: "Datasets" },
  { to: "/stale", label: "Stale" },
  { to: "/jobs", label: "Jobs" },
  { to: "/xes", label: "XES calibration", xes: true },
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
      sx={{ width: 120, flexShrink: 0 }}
      slotProps={{ inputLabel: { shrink: true } }}
    />
  );
}

/** Whether reloading now could lose something a person is typing or editing. */
function mightBeEditing(pathname: string): boolean {
  if (pathname.startsWith("/config")) return true;
  if (document.querySelector(".MuiDialog-root")) return true;
  const el = document.activeElement;
  return Boolean(el?.matches("input, textarea, select, [contenteditable]"));
}

/** "20261126T101500123Z" -> "2026-11-26 10:15 UTC" */
function buildTime(id: string | null): string {
  const m = id?.match(/^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})/);
  return m ? `${m[1]}-${m[2]}-${m[3]} ${m[4]}:${m[5]} UTC` : "dev server";
}

/** The visit's name; with other visits on the server, a menu to go to one
 * of them, at the same section (another page load: api/client.ts). */
function VisitSwitcher() {
  const visits = useVisits();
  const { pathname } = useLocation();
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  const others = visits.data?.visits.filter((v) => v.name !== visit) ?? [];
  const name = <Typography sx={{ fontWeight: 600 }}>{visit}</Typography>;
  if (!others.length) return name;
  const section = pathname.split("/")[1] ?? "";
  return (
    <>
      <Button
        color="inherit"
        onClick={(e) => setAnchor(e.currentTarget)}
        endIcon={<ArrowDropDownIcon />}
        title="Go to another visit"
        sx={{ textTransform: "none", flexShrink: 0 }}
      >
        {name}
      </Button>
      <Menu anchorEl={anchor} open={Boolean(anchor)} onClose={() => setAnchor(null)}>
        {others.map((v) => (
          <MenuItem key={v.name} component="a" href={visitHref(v.name, section)}>
            {v.name}
            {v.pending > 0 && (
              <Typography component="span" color="warning.main" sx={{ ml: 1 }}>
                {v.pending} pending
              </Typography>
            )}
          </MenuItem>
        ))}
        <Divider />
        <MenuItem component="a" href="/">
          All visits
        </MenuItem>
      </Menu>
    </>
  );
}

export default function Layout() {
  const { who } = useWho();
  const rose = usesRoseTheme(who);
  const live = useLiveUpdates();
  const status = useStatus();
  const s = status.data;
  const v = live.data;
  const { pathname } = useLocation();
  const outdated = isOutdated(v?.build);
  // Reload onto a new frontend build straight away, except where that could
  // throw away an edit: then the banner asks, and the check repeats each poll.
  // Only once per build: if a reload still gets the old page (a cache), stop
  // and leave the banner rather than reloading every poll.
  const serverBuild = v?.build;
  useEffect(() => {
    if (!outdated || !serverBuild || mightBeEditing(pathname)) return;
    try {
      if (sessionStorage.getItem("pal-reloaded-for") === serverBuild) return;
      sessionStorage.setItem("pal-reloaded-for", serverBuild);
    } catch {
      return; // no storage, so no way to stop a loop: leave it to the banner
    }
    window.location.reload();
  }, [outdated, serverBuild, pathname, v?.now]);
  useEffect(() => {
    setSiteTitle(s ? `pal · ${s.visit}` : "pal");
  }, [s]);
  return (
    <>
      <Birthday />
      <AppBar
        position="sticky"
        color="default"
        elevation={0}
        sx={{
          borderBottom: 1,
          borderColor: "divider",
          ...(rose && {
            bgcolor: "#7d3440",
            color: "white",
            "& .MuiButton-root, & .MuiIconButton-root:where(:not(.MuiIconButton-colorError, .MuiIconButton-colorWarning, .MuiIconButton-colorSuccess, .MuiIconButton-colorInfo)), & .MuiTypography-root, & .MuiInputBase-root, & .MuiInputLabel-root":
              {
                color: "inherit",
              },
            "& .MuiOutlinedInput-root .MuiOutlinedInput-notchedOutline": { borderColor: "white" },
            "& .MuiButton-root.active, & .MuiIconButton-root.active": {
              color: "inherit",
              bgcolor: "rgba(255, 255, 255, 0.16)",
            },
          }),
        }}
      >
        <Toolbar
          variant="dense"
          sx={{ gap: 2, py: 1, flexWrap: "nowrap", whiteSpace: "nowrap", overflowX: "auto" }}
        >
          {/* Out of the visit (main.tsx's basename): another page load */}
          <Box
            component="a"
            href="/"
            title="All visits"
            sx={{ display: "flex", my: "-6px", flexShrink: 0 }}
          >
            <Box
              component="img"
              src={logo}
              alt="pal: all visits"
              sx={{ height: 48, width: 48, borderRadius: 0.5 }}
            />
          </Box>
          <VisitSwitcher />
          <Box component="nav" sx={{ display: "flex", gap: 0.5, flexShrink: 0 }}>
            {NAV.filter((item) => !item.xes || s?.xes).map((item) => (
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
                ) : item.xes && s?.xes_calibrations_older ? (
                  <Badge
                    badgeContent={s.xes_calibrations_older}
                    color="warning"
                    title={`${s.xes_calibrations_older} run range${s.xes_calibrations_older === 1 ? " uses a calibration" : "s use calibrations"} made with an older xes`}
                    sx={{ mr: 1.5, "& .MuiBadge-badge": { right: -12 } }}
                  >
                    {item.label}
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
            <Typography variant="body2" color="text.secondary">
              {s.active_jobs} active ·{" "}
              {s.watching ? (
                `scan ${ago(v?.last_scan, v?.now) || "not yet"}`
              ) : (
                <span title="This visit's data directories aren't scanned for new files: see Settings">
                  not watching
                </span>
              )}
            </Typography>
          )}
          <Box sx={{ display: "flex", alignItems: "center", flexShrink: 0, gap: 0.5 }}>
            <Tooltip title="Settings">
              <IconButton
                component={NavLink}
                to="/config"
                aria-label="Settings"
                size="small"
                sx={{ "&.active": { color: "text.primary", bgcolor: "action.selected" } }}
              >
                <SettingsIcon />
              </IconButton>
            </Tooltip>
            <NotificationBell />
          </Box>
        </Toolbar>
      </AppBar>
      <Box component="main" sx={{ p: 2, pb: 8, maxWidth: 1600 }}>
        {live.isError && (
          <Alert severity="error" sx={{ mb: 2 }}>
            Can't reach the pal server, so this page isn't updating: {String(live.error)}
          </Alert>
        )}
        {outdated && (
          <Alert
            severity="info"
            sx={{ mb: 2 }}
            action={
              <Button color="inherit" size="small" onClick={() => window.location.reload()}>
                Reload
              </Button>
            }
          >
            pal's web interface has been updated. It reloads by itself once you leave the editor, or
            reload now.
          </Alert>
        )}
        {[s?.config_error, s?.loop_error].filter(Boolean).map((msg) => (
          <Alert key={msg} severity="error" sx={{ mb: 2 }}>
            {msg}
          </Alert>
        ))}
        <Outlet />
      </Box>
      <Box component="footer" sx={{ px: 2, pb: 2, color: "text.disabled", typography: "caption" }}>
        pal {ownCommit ?? "dev"} · built {buildTime(ownBuild)}
      </Box>
    </>
  );
}
