// Apply a saved/system preference before the first paint; no network or AI work.
try {
  const prefs = JSON.parse(localStorage.getItem("gulunote.appearance") || "{}");
  const dark = prefs.colorMode === "dark" ||
    ((!prefs.colorMode || prefs.colorMode === "system") && matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.style.colorScheme = dark ? "dark" : "light";
  document.documentElement.style.backgroundColor = dark ? "#1b1c1f" : "#f5f6f8";
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", dark ? "#26272b" : "#ffffff");
} catch { /* The application can run with its default system preference. */ }
