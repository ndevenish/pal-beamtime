import { createContext, useCallback, useContext, useState, type ReactNode } from "react";

/** The name recorded with every change: kept in localStorage, edited in the header. */

const KEY = "pal-who";

function load(): string {
  try {
    return localStorage.getItem(KEY) ?? "";
  } catch {
    return "";
  }
}

interface WhoState {
  who: string;
  setWho: (name: string) => void;
}

const WhoContext = createContext<WhoState>({ who: "", setWho: () => {} });

export function WhoProvider({ children }: { children: ReactNode }) {
  const [who, setState] = useState(load);
  const setWho = useCallback((name: string) => {
    setState(name);
    try {
      localStorage.setItem(KEY, name.trim());
    } catch {
      // private window: the name lasts until reload
    }
  }, []);
  return <WhoContext.Provider value={{ who, setWho }}>{children}</WhoContext.Provider>;
}

// eslint-disable-next-line react-refresh/only-export-components
export function useWho(): WhoState {
  return useContext(WhoContext);
}
