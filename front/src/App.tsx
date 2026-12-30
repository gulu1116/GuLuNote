import { primaryButton } from "./components/buttons";
import { CapturePage } from "./captures";
import { ArchiveRedirect, Startup, Target } from "./components/WorkspaceRoute";
import { Component, type ComponentType, type ReactNode, useEffect } from "react";
import {
  createBrowserRouter,
  createRoutesFromElements,
  Route,
  RouterProvider,
  useLocation,
  useRouteError,
} from "react-router-dom";
import { LibraryProvider } from "./data/context";
import { AppearanceProvider } from "./hooks/appearance";
import { AppShell } from "./components/AppShell";
import { ConfirmHost } from "./components/ConfirmHost";
import { Home } from "./pages/Home";
import { Organize } from "./pages/Organize";
import { Trash } from "./pages/Trash";
import { Library } from "./pages/Library";
import { Search } from "./pages/Search";
import { Planner } from "./pages/Planner";
import { Settings, Activity } from "./pages/Settings";
import { isModuleLoadFailure, recoverPage } from "./lib/module-recovery";

function PageFailure({ moduleFailed = false }: { moduleFailed?: boolean }) {
  return (
    <main className="fatal-error" role="alert">
      <h1>{moduleFailed ? "页面资源未能加载" : "页面暂时遇到了问题"}</h1>
      <p>
        {moduleFailed
          ? "可能已更新版本或网络中断。请检查连接后重新加载，已保存的笔记不受影响。"
          : "已经保存的笔记仍保留在当前存储中。请刷新页面重试。"}
      </p>
      <div className="action-row">
        {primaryButton("重新加载", () => location.reload())}
        <a href="/home" className="secondary">
          返回工作台
        </a>
      </div>
    </main>
  );
}

function RouteFailure() {
  const error = useRouteError();
  const moduleFailed = isModuleLoadFailure(error);
  useEffect(() => {
    if (!moduleFailed) return;
    const controller = new AbortController();
    void recoverPage(controller.signal);
    return () => controller.abort();
  }, [error, moduleFailed]);
  return <PageFailure moduleFailed={moduleFailed} />;
}

class Boundary extends Component<{ children: ReactNode }, { error: boolean }> {
  state = { error: false };
  static getDerivedStateFromError() {
    return { error: true };
  }
  componentDidCatch(error: Error) {
    console.error("GuLuNote page failed:", error.message);
  }
  render() {
    return this.state.error ? <PageFailure /> : this.props.children;
  }
}
function LibraryRoute() {
  return <Library key={useLocation().key} />;
}

function lazyPage(load: () => Promise<{ default: ComponentType }>) {
  return async () => ({ Component: (await load()).default });
}

function targetPage(Page: ComponentType) {
  return {
    Component: () => (
      <Target>
        <Page />
      </Target>
    ),
  };
}

const router = createBrowserRouter(
  createRoutesFromElements(
    <>
      <Route
        path="print/transfer/:id"
        errorElement={<RouteFailure />}
        lazy={async () => ({
          Component: (await import("./pages/PrintTransfer")).PrintTransfer,
        })}
      />
      <Route element={<AppShell />} errorElement={<RouteFailure />}>
        <Route index element={<Startup />} />
        <Route path="templates" lazy={lazyPage(() => import("./pages/Templates"))} />
        <Route path="projects/*" lazy={lazyPage(() => import("./pages/Projects"))} />
        <Route path="resources/*" lazy={lazyPage(() => import("./pages/Resources"))} />
        <Route path="reports" lazy={lazyPage(() => import("./pages/Reports"))} />
        <Route path="tools/:tool?" lazy={lazyPage(() => import("./pages/Tools"))} />
        <Route path="home" element={<Home />} />
        <Route path="library" element={<LibraryRoute />} />
        <Route path="archive" element={<ArchiveRedirect />} />
        <Route path="trash" element={<Trash />} />
        <Route path="organize" element={<Organize />} />
        <Route
          path="knowledge"
          lazy={async () => targetPage((await import("./pages/Knowledge")).Knowledge)}
        />
        <Route
          path="sections/:section/folders/:folderId"
          element={
            <Target>
              <LibraryRoute />
            </Target>
          }
        />
        <Route path="inbox" element={<LibraryRoute />} />
        <Route
          path="notes/:id"
          lazy={async () => targetPage((await import("./pages/Editor")).Editor)}
        />
        <Route path="search" element={<Search />} />
        <Route path="captures" element={<CapturePage />} />
        <Route path="planner" element={<Planner />} />
        <Route
          path="assistant"
          lazy={async () => ({
            Component: (await import("./pages/Assistant")).Assistant,
          })}
        />
        <Route path="settings" element={<Settings />} />
        <Route path="settings/:tab" element={<Settings />} />
        <Route path="activity" element={<Activity />} />
        <Route
          path="*"
          element={
            <section className="content-panel glass">
              <h1>这个页面不存在</h1>
              <a href="/home">返回工作台</a>
            </section>
          }
        />
      </Route>
    </>,
  ),
);
export default function App() {
  return (
    <Boundary>
      <AppearanceProvider>
        <LibraryProvider>
          <RouterProvider router={router} />
          <ConfirmHost />
        </LibraryProvider>
      </AppearanceProvider>
    </Boundary>
  );
}
