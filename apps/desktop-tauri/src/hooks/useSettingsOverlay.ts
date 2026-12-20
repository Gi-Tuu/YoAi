import { useCallback, useRef, useState } from "react";
import { flushSync } from "react-dom";
import type { Destination } from "../lib/sidebar";

type ViewTransitionDoc = Document & {
  startViewTransition?: (callback: () => void) => { finished: Promise<void> };
};

/** 设置页转场与纸墨主题切换动画（单属性 View Transition）。 */
export function useSettingsOverlay(
  motion: boolean,
  theme: "dark" | "light",
  applyTheme: (next: "dark" | "light") => void,
) {
  const [settingsTarget, setSettingsTarget] = useState<Destination | null>(null);
  const themeTransitioningRef = useRef(false);
  const settingsTurn = useRef(0);
  const settingsOpen = settingsTarget !== null;

  function openSettings(target: Destination | null, after?: () => void) {
    const id = ++settingsTurn.current;
    const commit = () => {
      if (id !== settingsTurn.current) return;
      setSettingsTarget(target);
      after?.();
    };
    const doc = document as ViewTransitionDoc;
    if (!motion || !doc.startViewTransition || window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
      commit();
      return;
    }
    const root = doc.documentElement;
    const launcher = document.querySelector(".settings-gear")?.getBoundingClientRect();
    root.style.setProperty("--launcher-x", (launcher ? launcher.left + launcher.width / 2 : 80) + "px");
    root.style.setProperty("--launcher-y", (launcher ? launcher.top + launcher.height / 2 : innerHeight - 80) + "px");
    root.dataset.settingsTurn = target ? "open" : "close";
    const cleanup = () => { if (settingsTurn.current === id) delete root.dataset.settingsTurn; };
    try {
      const transition = doc.startViewTransition!(() => flushSync(commit));
      void transition.finished.then(cleanup, cleanup);
    } catch {
      cleanup();
      commit();
    }
  }

  const toggleThemeFromSun = useCallback((origin: { x: number; y: number }) => {
    if (themeTransitioningRef.current) return;
    const next = theme === "light" ? "dark" : "light";
    const root = document.documentElement;
    root.style.setProperty("--theme-origin-x", `${origin.x}px`);
    root.style.setProperty("--theme-origin-y", `${origin.y}px`);
    const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
    const switchNow = () => {
      flushSync(() => applyTheme(next));
    };
    const doc = document as ViewTransitionDoc;
    if (reduce || typeof doc.startViewTransition !== "function") {
      switchNow();
      return;
    }
    try {
      themeTransitioningRef.current = true;
      const transition = doc.startViewTransition(switchNow);
      void transition.finished.finally(() => { themeTransitioningRef.current = false; });
    } catch {
      themeTransitioningRef.current = false;
      switchNow();
    }
  }, [theme, applyTheme]);

  return { settingsTarget, setSettingsTarget, settingsOpen, openSettings, toggleThemeFromSun };
}