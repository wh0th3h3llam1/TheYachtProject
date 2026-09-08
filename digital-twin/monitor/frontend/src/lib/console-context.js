import { createContext, useContext } from "react";

/** Shared live state polled once at the app shell: health, alerts, stats. */
export const ConsoleContext = createContext({
  health: { data: null, ok: null },
  alerts: { data: null, ok: null },
  stats: { data: null, ok: null },
  online: null,
  refreshAlerts: () => {},
  refreshStats: () => {}
});

export const useConsole = () => useContext(ConsoleContext);
