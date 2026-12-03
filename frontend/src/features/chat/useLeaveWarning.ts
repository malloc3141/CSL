"use client";

import { useEffect, useRef } from "react";

/**
 * While `active` (a discussion that was not ended), asks before the learner leaves the classroom page:
 * - closing the tab, reloading or typing another address: the browser's own "Leave site?" dialog. Browsers
 *   show only their own text there, so when the learner stays, `onStay` points them at "End discussion".
 * - a link in the app (the brand, My page): a confirm dialog with `message`; `onStay` if they cancel.
 */
export function useLeaveWarning(active: boolean, message: string, onStay: () => void) {
  const latest = useRef({ message, onStay });
  useEffect(() => {
    latest.current = { message, onStay };
  });

  useEffect(() => {
    if (!active) return;
    let stayTimer: number | undefined;
    const beforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = ""; // older browsers show the dialog only with this
      // Timers wait while the dialog is open, so this runs once the learner chose to stay. (A reload that
      // was confirmed can still be loading when it runs; the reminder then flashes on the page being left.)
      window.clearTimeout(stayTimer);
      stayTimer = window.setTimeout(() => latest.current.onStay(), 1000);
    };
    const leftAnyway = () => window.clearTimeout(stayTimer);
    const click = (event: MouseEvent) => {
      if (event.defaultPrevented || event.button !== 0) return;
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return; // a new tab or window
      const link = event.target instanceof Element ? event.target.closest("a[href]") : null;
      if (!(link instanceof HTMLAnchorElement) || (link.target && link.target !== "_self") || link.hasAttribute("download")) {
        return;
      }
      const url = new URL(link.href, window.location.href);
      if (url.origin === window.location.origin && url.pathname === window.location.pathname) return;
      if (window.confirm(latest.current.message)) return; // leave: the link does its usual work
      // Captured on the document, before React's handlers: Next's <Link> never sees the click.
      event.preventDefault();
      event.stopPropagation();
      latest.current.onStay();
    };
    window.addEventListener("beforeunload", beforeUnload);
    window.addEventListener("pagehide", leftAnyway);
    document.addEventListener("click", click, true);
    return () => {
      window.clearTimeout(stayTimer);
      window.removeEventListener("beforeunload", beforeUnload);
      window.removeEventListener("pagehide", leftAnyway);
      document.removeEventListener("click", click, true);
    };
  }, [active]);
}
