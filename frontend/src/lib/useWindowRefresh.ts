import { useEffect } from "react";

/** Refresh when the server's next registration window changes or the tab regains focus. */
export function useWindowRefresh(refreshAt: number | null, load: () => void) {
  useEffect(() => {
    const timer = refreshAt === null ? undefined : window.setTimeout(
      load, Math.min(2_147_483_647, Math.max(0, refreshAt - Date.now())),
    );
    window.addEventListener("focus", load);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener("focus", load);
    };
  }, [refreshAt, load]);
}
