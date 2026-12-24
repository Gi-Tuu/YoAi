import { particleField, settingsDuration, textBlend } from "../lib/settingsParticles";
import { useCallback, useLayoutEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import type { Destination } from "../lib/sidebar";

type ViewTransitionDoc = Document & {
  startViewTransition?: (callback: () => void) => { finished: Promise<void> };
};

// A single reversible timeline avoids a forced style read on rapid close.
// Cap frame deltas so a cold raster pass cannot consume the whole entrance.
export function settingsMotion(layer:HTMLElement) {
  const duration = settingsDuration;
  const field=particleField(layer);
  const home=layer.parentElement?.querySelector<HTMLElement>(":scope > .toc");
  const nav=layer.querySelector<HTMLElement>(":scope > .settings-nav");
  function fadeLists(t:number){
    const opacity=String(1-textBlend(t));
    if(home)home.style.opacity=t<.5?opacity:"0";
    if(nav)nav.style.opacity=t>.5?opacity:"0";
  }
  function clear(){
    home?.style.removeProperty("opacity");
    nav?.style.removeProperty("opacity");
    field?.clear();
  }
  const animation = layer.animate([
    {opacity:0},{opacity:0,offset:.48},{opacity:1,offset:.52},{opacity:1},
  ], {duration, easing:"linear", fill:"both"});
  animation.pause();
  let position = 12, frame = 0, previous = 0;
  let onExit: (()=>void) | undefined;
  const tick = (now:number) => {
    frame = 0;
    const delta = Math.min(32, Math.max(0, now - previous));
    previous = now;
    position = Math.max(0, Math.min(duration, position + (onExit ? -1 : 1)*delta));
    animation.currentTime = position;
    if (position === 0 && onExit) { clear(); onExit(); return; }
    fadeLists(position/duration);
    field?.paint(position/duration);
    if (position === duration && !onExit) {
      clear();
      animation.cancel(); // Release the composited layer when at rest.
      window.dispatchEvent(new Event("yoai:settings-settled"));
      return;
    }
    frame = requestAnimationFrame(tick);
  };
  function start() {
    if (frame) return;
    fadeLists(position/duration);
    previous = performance.now();
    animation.pause();
    animation.currentTime = position;
    frame = requestAnimationFrame(tick);
  }
  return {
    enter() {
      if (position === duration && !onExit) return;
      onExit = undefined;
      start();
    },
    exit(done:()=>void) {
      if (onExit) return;
      onExit = done;
      start();
    },
    dispose() { clear(); cancelAnimationFrame(frame); animation.cancel(); }
  };
}

/** 设置页转场与纸墨主题切换动画（单属性 View Transition）。 */
export function useSettingsOverlay(
  motion: boolean,
  theme: "dark" | "light",
  applyTheme: (next: "dark" | "light") => void,
) {
  const [settingsTarget, setSettingsTarget] = useState<Destination | null>(null);
  const themeTransitioningRef = useRef(false);
  const settingsOpen = settingsTarget !== null;
  const origin = useRef<HTMLElement | null>(null);
  const transition = useRef<ReturnType<typeof settingsMotion> | null>(null);
  const animate = motion && !window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

  useLayoutEffect(() => {
    if (!settingsOpen) {
      if (origin.current?.isConnected) origin.current.focus({preventScroll:true});
      origin.current = null;
      return;
    }
    const layer = document.querySelector<HTMLElement>(".settings-page");
    if (!layer) return;
    const focusBack = () => document.querySelector<HTMLElement>(".settings-gear")?.focus({preventScroll:true});
    if (!layer.animate || !animate) { focusBack(); return; }
    const turn = settingsMotion(layer);
    transition.current = turn;
    turn.enter();
    // Focus after layout, and never steal it from a user who already started typing.
    const focusFrame = requestAnimationFrame(() => {
      if (!layer.contains(document.activeElement) && !document.activeElement?.closest("#rail-dock")) focusBack();
    });
    return () => {
      cancelAnimationFrame(focusFrame);
      turn.dispose();
      transition.current = null;
    };
  }, [settingsOpen]);

  function openSettings(target: Destination | null, after?: () => void) {
    if (target) {
      if (!settingsOpen) origin.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
      transition.current?.enter();
      setSettingsTarget(target);
      after?.();
      return;
    }
    const commit = () => {
      setSettingsTarget(null);
      after?.();
    };
    if (!animate || !transition.current || document.hidden) { commit(); return; }
    transition.current.exit(() => flushSync(commit));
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