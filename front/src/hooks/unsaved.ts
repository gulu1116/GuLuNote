import { useCallback, useEffect, useLayoutEffect } from "react";
import { useBlocker } from "react-router-dom";
import { discard } from "../lib/confirm";

// 刷新或退出浏览器时由浏览器负责警告，页面内的路由切换在下方单独处理。
export function useBeforeUnload(dirty: boolean) {
  const leave = useCallback((e: BeforeUnloadEvent) => {
    e.preventDefault();
    e.returnValue = "";
  }, []);
  const release = useCallback(
    () => window.removeEventListener("beforeunload", leave),
    [leave],
  );
  useLayoutEffect(() => {
    if (!dirty) return;
    window.addEventListener("beforeunload", leave);
    return release;
  }, [dirty, leave, release]);
  return release;
}

export function useUnsavedChanges(dirty: boolean, busy = false) {
  const release = useBeforeUnload(dirty);
  const blocker = useBlocker(
    ({ currentLocation, nextLocation }) =>
      (dirty || busy) &&
      (currentLocation.pathname !== nextLocation.pathname ||
        currentLocation.search !== nextLocation.search),
  );
  useEffect(() => {
    if (blocker.state !== "blocked") return;
    if (busy) return blocker.reset();
    let active = true;
    void discard("离开并放弃尚未保存的设置？").then((ok) => {
      if (!active) return;
      if (!ok) return blocker.reset();
      // 地址可能先于旧表单卸载而变化，立即刷新也只需确认一次。
      release();
      blocker.proceed();
    });
    return () => {
      active = false;
    };
  }, [blocker, busy, release]);
}
