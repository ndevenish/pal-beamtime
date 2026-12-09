import NotificationsIcon from "@mui/icons-material/Notifications";
import NotificationsNoneIcon from "@mui/icons-material/NotificationsNone";
import Alert from "@mui/material/Alert";
import AlertTitle from "@mui/material/AlertTitle";
import Badge from "@mui/material/Badge";
import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import IconButton from "@mui/material/IconButton";
import Link from "@mui/material/Link";
import Popover from "@mui/material/Popover";
import Tooltip from "@mui/material/Tooltip";
import Typography from "@mui/material/Typography";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link as RouterLink } from "react-router";
import { call, client, type Schemas, visit } from "../api/client";
import { ago } from "../format";
import { JobIdLink, JobText } from "./common";

type Notification = Schemas["Notification"];

const SEVERITY_ORDER: Notification["severity"][] = ["error", "warning", "info", "success"];

/** Dismissed notification ids, per browser. A notification keeps its id while
 * it applies, so a dismissed one stays dismissed across pages and reloads. */
const LEGACY_KEY = "pal-dismissed-notifications";
// Per visit: each has its own notifications, and their ids can repeat
const KEY = `${LEGACY_KEY}:${visit ?? ""}`;

function loadDismissed(): string[] {
  try {
    // Those dismissed before there were visits, until this visit's are saved
    const stored = localStorage.getItem(KEY) ?? localStorage.getItem(LEGACY_KEY);
    const value: unknown = JSON.parse(stored ?? "[]");
    return Array.isArray(value) ? value.filter((v) => typeof v === "string") : [];
  } catch {
    return [];
  }
}

function saveDismissed(ids: string[]) {
  try {
    localStorage.setItem(KEY, JSON.stringify(ids));
  } catch {
    // no storage: dismissals last until the page is reloaded
  }
}

/** The bell in the header: lit, with a count, while there are notifications
 * (notifications.py on the server) not dismissed in this browser; click it
 * for the list. */
export function NotificationBell() {
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  const [dismissed, setDismissed] = useState(loadDismissed);
  const query = useQuery({
    queryKey: ["notifications"],
    queryFn: () => call(client.GET("/api/notifications")),
    // A job goes quiet without any change to the database, which is what
    // the live updates follow, so look again every minute anyway
    refetchInterval: 60_000,
  });
  const items = query.data ?? [];
  const open = items.filter((n) => !dismissed.includes(n.id));
  const done = items.filter((n) => dismissed.includes(n.id));

  const dismiss = (ids: string[]) => {
    // Forget ids no longer current, so the list doesn't grow forever
    const current = new Set(items.map((n) => n.id));
    const next = [...dismissed.filter((id) => current.has(id)), ...ids];
    setDismissed(next);
    saveDismissed(next);
  };

  // The bell takes the colour of the most serious unread notice: green if
  // all that's new is good news
  const colour = SEVERITY_ORDER.find((sev) => open.some((n) => n.severity === sev));
  const label = open.length
    ? `${open.length} notification${open.length > 1 ? "s" : ""}`
    : "No new notifications";
  return (
    <>
      <Tooltip title={label}>
        <IconButton
          aria-label={label}
          onClick={(e) => setAnchor(e.currentTarget)}
          color={colour ?? "default"}
          size="small"
        >
          <Badge badgeContent={open.length} color={colour ?? "default"}>
            {open.length ? <NotificationsIcon /> : <NotificationsNoneIcon />}
          </Badge>
        </IconButton>
      </Tooltip>
      <Popover
        open={!!anchor}
        anchorEl={anchor}
        onClose={() => setAnchor(null)}
        anchorOrigin={{ vertical: "bottom", horizontal: "right" }}
        transformOrigin={{ vertical: "top", horizontal: "right" }}
      >
        <Box sx={{ p: 1.5, width: 440, maxHeight: "70vh", overflowY: "auto" }}>
          <Box sx={{ display: "flex", alignItems: "center", mb: 1 }}>
            <Typography sx={{ fontWeight: 600, flexGrow: 1 }}>Notifications</Typography>
            {open.length > 1 && (
              <Button size="small" onClick={() => dismiss(open.map((n) => n.id))}>
                Dismiss all
              </Button>
            )}
          </Box>
          {!items.length && (
            <Typography variant="body2" color="text.secondary">
              Nothing needs looking at.
            </Typography>
          )}
          {open.map((n) => (
            <Item
              key={n.id}
              n={n}
              onDismiss={() => dismiss([n.id])}
              onFollow={() => setAnchor(null)}
            />
          ))}
          {done.length > 0 && (
            <>
              <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 1 }}>
                Dismissed, still current
              </Typography>
              {done.map((n) => (
                <Item key={n.id} n={n} muted onFollow={() => setAnchor(null)} />
              ))}
            </>
          )}
        </Box>
      </Popover>
    </>
  );
}

function Item({
  n,
  muted = false,
  onDismiss,
  onFollow,
}: {
  n: Notification;
  muted?: boolean;
  onDismiss?: () => void;
  onFollow: () => void;
}) {
  return (
    <Alert
      severity={n.severity}
      variant={muted ? "outlined" : "standard"}
      onClose={onDismiss}
      sx={{ mb: 1, opacity: muted ? 0.7 : 1 }}
    >
      <AlertTitle>
        <JobText text={n.title} onFollow={onFollow} />
      </AlertTitle>
      <Typography variant="body2">
        <JobText text={n.text} onFollow={onFollow} />
      </Typography>
      <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.5 }}>
        {ago(n.time)}
        {n.job_id != null && (
          <>
            {" · job "}
            <JobIdLink jobId={n.job_id} onClick={onFollow} />
          </>
        )}
        {n.link && (
          <>
            {" · "}
            <Link component={RouterLink} to={n.link} onClick={onFollow}>
              {n.link_label ?? "open"}
            </Link>
          </>
        )}
      </Typography>
    </Alert>
  );
}
