import { createRoot } from "react-dom/client";
import App from "./App";
import "./styles/design.css";
import "./styles/application.css";
import "./styles/workspace.css";
import "./styles/knowledge.css";
import "./styles/assistant.css";
import "./styles/planner.css";
createRoot(document.getElementById("root")!).render(<App />);
if (import.meta.env.PROD && "serviceWorker" in navigator)
  window.addEventListener("load", () => {
    void navigator.serviceWorker.register("/sw.js").catch(() => {
      /* 普通 HTTP 环境不支持离线壳；在线功能继续可用。 */
    });
  });
import "./styles/actions.css";
import "./styles/navigation.css";
import "./styles/features.css";
import "./styles/disclosure.css";
import "./styles/home.css";
import "./styles/management.css";
import "./styles/interaction.css";
import "./styles/theme.css";
import "./styles/charts.css";
