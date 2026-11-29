import Alert, { type AlertColor } from "@mui/material/Alert";
import MuiLink from "@mui/material/Link";
import Snackbar from "@mui/material/Snackbar";
import { createContext, useCallback, useContext, useState, type ReactNode } from "react";
import { Link as RouterLink } from "react-router";

/** Short confirmations ("Saved", "3 runs confirmed") shown as a snackbar.
 * `link` adds an action (e.g. "Active jobs") to the snackbar. */

export type NotifyLink = { to: string; label: string };
type Notify = (message: string, severity?: AlertColor, link?: NotifyLink) => void;

const NotifyContext = createContext<Notify>(() => {});

export function NotifyProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<{
    message: string;
    severity: AlertColor;
    link?: NotifyLink;
    key: number;
  }>();
  const notify = useCallback<Notify>((message, severity = "success", link) => {
    setState({ message, severity, link, key: Date.now() });
  }, []);
  return (
    <NotifyContext.Provider value={notify}>
      {children}
      <Snackbar
        key={state?.key}
        open={!!state}
        autoHideDuration={5000}
        onClose={() => setState(undefined)}
        anchorOrigin={{ vertical: "bottom", horizontal: "center" }}
        action={
          state?.link ? (
            <MuiLink
              component={RouterLink}
              to={state.link.to}
              onClick={() => setState(undefined)}
              sx={{ mr: 0.5, fontSize: 14 }}
            >
              {state.link.label}
            </MuiLink>
          ) : undefined
        }
      >
        <Alert
          severity={state?.severity ?? "success"}
          variant="filled"
          onClose={() => setState(undefined)}
        >
          {state?.message}
        </Alert>
      </Snackbar>
    </NotifyContext.Provider>
  );
}

// eslint-disable-next-line react-refresh/only-export-components
export function useNotify(): Notify {
  return useContext(NotifyContext);
}
