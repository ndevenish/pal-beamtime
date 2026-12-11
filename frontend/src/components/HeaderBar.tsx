import AccountCircleIcon from "@mui/icons-material/AccountCircle";
import AppBar from "@mui/material/AppBar";
import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import ListItemText from "@mui/material/ListItemText";
import Menu from "@mui/material/Menu";
import MenuItem from "@mui/material/MenuItem";
import TextField from "@mui/material/TextField";
import Toolbar from "@mui/material/Toolbar";
import { useRef, useState, type ReactNode } from "react";
import { useMe } from "../api/queries";
import logo from "../assets/Marv.png";
import { usesRoseTheme } from "../theme";
import { useWho } from "../who";

/** Logging out is a POST, so a link elsewhere can't do it: a form. */
function LogoutForm({ action, formRef }: { action: string; formRef: React.Ref<HTMLFormElement> }) {
  return <form ref={formRef} method="post" action={action} style={{ display: "none" }} />;
}

/** Who is using pal: the logged-in user with a Log out item (users and oidc
 * modes), else the name field, plus Log out when the shared password is set. */
export function WhoField() {
  const { fixed, displayName, who } = useWho();
  const me = useMe().data;
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  const form = useRef<HTMLFormElement>(null);
  if (fixed) {
    return (
      <>
        <Button
          color="inherit"
          startIcon={<AccountCircleIcon />}
          onClick={(e) => setAnchor(e.currentTarget)}
          title={`Logged in as ${who}: recorded with every change you make`}
          sx={{ textTransform: "none", flexShrink: 0 }}
        >
          {displayName}
        </Button>
        <Menu anchorEl={anchor} open={Boolean(anchor)} onClose={() => setAnchor(null)}>
          <MenuItem disabled>
            <ListItemText primary={displayName} secondary={who} />
          </MenuItem>
          {me?.logout && <MenuItem onClick={() => form.current?.submit()}>Log out</MenuItem>}
        </Menu>
        {me?.logout && <LogoutForm action={me.logout} formRef={form} />}
      </>
    );
  }
  return (
    <>
      <NameField />
      {me?.logout && (
        <>
          <Button
            color="inherit"
            size="small"
            onClick={() => form.current?.submit()}
            sx={{ flexShrink: 0 }}
          >
            Log out
          </Button>
          <LogoutForm action={me.logout} formRef={form} />
        </>
      )}
    </>
  );
}

function NameField() {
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

/** The bar at the top of every page: the logo, which goes to the list of
 * visits, then `children` (a visit's name and pages, the name field...). */
export function HeaderBar({ children }: { children: ReactNode }) {
  const { who } = useWho();
  const rose = usesRoseTheme(who);
  return (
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
        {/* Out of any visit (main.tsx's basename): another page load */}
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
        {children}
      </Toolbar>
    </AppBar>
  );
}
