import ArrowDropDownIcon from "@mui/icons-material/ArrowDropDown";
import SettingsIcon from "@mui/icons-material/SettingsOutlined";
import Alert from "@mui/material/Alert";
import Badge from "@mui/material/Badge";
import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import Divider from "@mui/material/Divider";
import IconButton from "@mui/material/IconButton";
import Menu from "@mui/material/Menu";
import MenuItem from "@mui/material/MenuItem";
import Tooltip from "@mui/material/Tooltip";
import Typography from "@mui/material/Typography";
import { useEffect, useState } from "react";
import { NavLink, Outlet, useLocation } from "react-router";
import { visit, visitHref } from "../api/client";
import {
  isOutdated,
  ownBuild,
  ownVersion,
  useLiveUpdates,
  useCanEdit,
  useStatus,
  useVisits,
} from "../api/queries";
import { ago } from "../format";
import { setSiteTitle } from "../title";
import Birthday from "./Birthday";
import { HeaderBar, WhoField } from "./HeaderBar";
import { NotificationBell } from "./Notifications";

const NAV = [
  { to: "/", label: "Runs", end: true },
  { to: "/pending", label: "Pending" },
  { to: "/datasets", label: "Datasets" },
  { to: "/stale", label: "Stale" },
  { to: "/jobs", label: "Jobs" },
  { to: "/xes", label: "XES calibration", xes: true },
];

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
  const live = useLiveUpdates();
  const status = useStatus();
  const s = status.data;
  const canEdit = useCanEdit();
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
      <HeaderBar>
        <VisitSwitcher />
        <Box component="nav" sx={{ display: "flex", gap: 0.5, flexShrink: 0 }}>
          {NAV.filter(
            (item) =>
              (!item.xes || s?.xes) &&
              // A finished visit (not watched) has nothing new to confirm
              !(item.label === "Pending" && s && !s.watching && !s.pending),
          ).map((item) => (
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
            {!canEdit && (
              <span title="You can look at this visit but not change it"> · view only</span>
            )}
            {s.runs_locked && (
              <span title="This visit's runs can't be annotated, marked or confirmed: see Settings">
                {" "}
                · runs locked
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
      </HeaderBar>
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
            pal's web interface has been updated
            {v?.build_version && v.build_version !== ownVersion ? ` to ${v.build_version}` : ""}. It
            reloads by itself once you leave the editor, or reload now.
          </Alert>
        )}
        {[s?.config_error, s?.loop_error].filter(Boolean).map((msg) => (
          <Alert key={msg} severity="error" sx={{ mb: 2 }}>
            {msg}
          </Alert>
        ))}
        {(s?.warnings ?? []).map((msg) => (
          <Alert key={msg} severity="warning" sx={{ mb: 2 }}>
            {msg}
          </Alert>
        ))}
        <Outlet />
      </Box>
      <Box component="footer" sx={{ px: 2, pb: 2, color: "text.disabled", typography: "caption" }}>
        pal {ownVersion ?? "dev"} · built {buildTime(ownBuild)}
        {v && v.server_version !== ownVersion && ` · server ${v.server_version}`}
      </Box>
    </>
  );
}
