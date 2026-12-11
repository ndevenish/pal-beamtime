import { createContext, useCallback, useContext, useState, type ReactNode } from "react";
import { useMe } from "./api/queries";

/**
 * The name recorded with every change. Without a login, or with the shared
 * password, it is typed in the header and kept in localStorage. Logged in as
 * a user (users and oidc modes) it is the username, which the server records
 * whatever is sent, and it can't be edited.
 */

const KEY = "pal-who";

// eslint-disable-next-line react-refresh/only-export-components
export function storedWho(): string {
  try {
    return localStorage.getItem(KEY)?.trim() ?? "";
  } catch {
    return "";
  }
}

interface WhoState {
  who: string;
  setWho: (name: string) => void;
  /** The logged-in user's: not editable. */
  fixed: boolean;
  /** Shown in the header for a fixed name. */
  displayName: string | null;
}

const WhoContext = createContext<WhoState>({
  who: "",
  setWho: () => {},
  fixed: false,
  displayName: null,
});

export function WhoProvider({ children, initialWho }: { children: ReactNode; initialWho: string }) {
  const [typed, setState] = useState(initialWho);
  const me = useMe().data;
  const setWho = useCallback((name: string) => {
    setState(name);
    try {
      localStorage.setItem(KEY, name.trim());
    } catch {
      // private window: the name lasts until reload
    }
  }, []);
  const username = me?.username ?? null;
  const value: WhoState = username
    ? { who: username, setWho: () => {}, fixed: true, displayName: me?.name ?? username }
    : { who: typed, setWho, fixed: false, displayName: null };
  return <WhoContext.Provider value={value}>{children}</WhoContext.Provider>;
}

// eslint-disable-next-line react-refresh/only-export-components
export function useWho(): WhoState {
  return useContext(WhoContext);
}
