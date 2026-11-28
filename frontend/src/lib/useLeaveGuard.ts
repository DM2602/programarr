import { useCallback, useEffect, useRef } from "react";
import { useBlocker } from "react-router";
import { useDialogs } from "../components/Dialogs";

/** While there are changes nobody saved or applied: ask before another page opens, and let the browser ask
 *  before the tab is closed or reloaded. Returns a function to call right before the page itself moves on
 *  (after saving, say), so that move is not asked about. */
export function useLeaveGuard(active: boolean, title = "Leave without saving?") {
  const dialogs = useDialogs();
  const activeRef = useRef(active);
  activeRef.current = active;
  const allowed = useRef(false);
  const blocker = useBlocker(({ currentLocation, nextLocation }) => {
    if (allowed.current) {
      allowed.current = false;
      return false;
    }
    return activeRef.current && currentLocation.pathname !== nextLocation.pathname;
  });
  const latest = useRef(blocker);
  latest.current = blocker;

  useEffect(() => {
    if (blocker.state !== "blocked") return;
    void dialogs.confirm({ title, confirm: "Leave", danger: true }).then((leave) => {
      const current = latest.current;
      if (current.state !== "blocked") return;
      if (leave) current.proceed();
      else current.reset();
    });
  }, [blocker.state, dialogs, title]);

  useEffect(() => {
    if (!active) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [active]);

  return useCallback(() => {
    allowed.current = true;
  }, []);
}
