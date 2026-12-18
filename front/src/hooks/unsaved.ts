import { useEffect } from "react";
export function useUnsavedChanges(dirty: boolean, watchClicks = true) {
  useEffect(() => {
    if (!dirty) return;
    const leave = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    const navigate = (e: MouseEvent) => {
      if (
        (e.target as Element).closest(
          ".sidebar .nav,.settings-nav button,.top-actions button,.mobile-head .brand",
        ) &&
        !confirm("离开并放弃尚未保存的设置？")
      ) {
        e.preventDefault();
        e.stopPropagation();
      }
    };
    window.addEventListener("beforeunload", leave);
    if (watchClicks) document.addEventListener("click", navigate, true);
    return () => {
      window.removeEventListener("beforeunload", leave);
      document.removeEventListener("click", navigate, true);
    };
  }, [dirty, watchClicks]);
}
