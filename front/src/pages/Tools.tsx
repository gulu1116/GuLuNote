import { ToolDraft, useToolScope } from "../hooks/tool-draft";
import { lazy, Suspense } from "react";
import {
  Link,
  Navigate,
  NavLink,
  useParams,
  useSearchParams,
} from "react-router-dom";
import { capabilities } from "../data/session";
import { availableTools } from "../lib/tools";
import { Icon } from "../components/Primitives";
import "../styles/tools.css";

const panels = {
  focus: lazy(() => import("../routines/Focus")),
  habits: lazy(() => import("../routines/Habits")),
  dates: lazy(() => import("../occasions/Dates")),
  handoff: lazy(() => import("../occasions/Handoff")),
};

export default function Tools() {
  const { tool } = useParams();
  const [params] = useSearchParams();
  const cap = capabilities();
  const pages = availableTools(cap);
  const key = pages.find(([key]) => key === tool)?.[0];
  const mini = tool === "focus" && params.has("mini");
  const { access, draft } = useToolScope(mini ? "mini" : tool || "", params);
  if (!tool && pages.length)
    return <Navigate replace to={"/tools/" + pages[0][0]} />;
  const Panel = key && panels[key];
  const content = Panel && (
    <ToolDraft.Provider key={access} value={draft}>
      <Suspense fallback={mini ? null : <p role="status">正在打开…</p>}>
        <Panel />
      </Suspense>
    </ToolDraft.Provider>
  );
  if (mini && content) return content;
  return (
    <div className="tools-page">
      <div className="page-head">
        <h1>效率工具</h1>
        <div className="action-row">
          {cap?.reports_enabled && (
            <Link
              to={
                "/reports?tab=time&view=" +
                (key === "handoff" ? "focus" : key || "focus")
              }
            >
              <Icon name="chart" /> 时间统计
            </Link>
          )}
          <Link to="/settings/features" aria-label="管理工具" title="管理工具">
            <Icon name="settings" />
          </Link>
        </div>
      </div>
      <nav className="tool-tabs" aria-label="效率工具">
        {pages.map(([id, name]) => (
          <NavLink key={id} to={"/tools/" + id}>
            {name}
          </NavLink>
        ))}
      </nav>
      {content || (
        <p>
          该工具尚未开启。<Link to="/settings/features">管理功能</Link>
        </p>
      )}
    </div>
  );
}
