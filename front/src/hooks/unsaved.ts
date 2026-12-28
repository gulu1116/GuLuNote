import { useEffect } from "react";
import { useBlocker } from "react-router-dom";
import { discard } from "../lib/confirm";

// 刷新或退出浏览器时由浏览器负责警告，页面内的路由切换在下方单独处理。
export function useBeforeUnload(dirty: boolean) {
  useEffect(() => {
    if (!dirty) return;
    const leave = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", leave);
    return () => window.removeEventListener("beforeunload", leave);
  }, [dirty]);
}

export function useUnsavedChanges(dirty: boolean, busy = false) {
  useBeforeUnload(dirty);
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
      if (ok) blocker.proceed();
      else blocker.reset();
    });
    return () => {
      active = false;
    };
  }, [blocker, busy]);
}
