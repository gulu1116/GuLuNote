import { CapturePage } from "./captures";
import { ArchiveRedirect, Startup, Target } from "./components/WorkspaceRoute";
import { Component, type ErrorInfo, type ReactNode } from "react";
import {
  createBrowserRouter,
  createRoutesFromElements,
  Route,
  RouterProvider,
  useLocation,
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
class Boundary extends Component<{ children: ReactNode }, { error: boolean }> {
  state = { error: false };
  static getDerivedStateFromError() {
    return { error: true };
  }
  componentDidCatch(error: Error, _info: ErrorInfo) {
    console.error("GuLuNote page failed:", error.message);
  }
  render() {
    return this.state.error ? (
      <main className="fatal-error">
        <h1>页面暂时遇到了问题</h1>
        <p>已经持久保存的笔记仍保留在当前存储中。请刷新页面重试。</p>
        <button className="primary" onClick={() => location.reload()}>
          重新加载
        </button>
      </main>
    ) : (
      this.props.children
    );
  }
}
function LibraryRoute() {
  return <Library key={useLocation().key} />;
}

const router = createBrowserRouter(
  createRoutesFromElements(
    <>
      <Route
        path="print/transfer/:id"
        lazy={async () => ({
          Component: (await import("./pages/PrintTransfer")).PrintTransfer,
        })}
      />
      <Route element={<AppShell />}>
        <Route index element={<Startup />} />
        <Route
          path="templates"
          lazy={async () => ({
            Component: (await import("./pages/Templates")).default,
          })}
        />
        <Route
          path="projects/*"
          lazy={async () => ({
            Component: (await import("./pages/Projects")).default,
          })}
        />
        <Route
          path="resources/*"
          lazy={async () => ({
            Component: (await import("./pages/Resources")).default,
          })}
        />
        <Route
          path="reports"
          lazy={async () => ({
            Component: (await import("./pages/Reports")).default,
          })}
        />
        <Route
          path="tools/:tool?"
          lazy={async () => ({
            Component: (await import("./pages/Tools")).default,
          })}
        />
        <Route path="home" element={<Home />} />
        <Route path="library" element={<LibraryRoute />} />
        <Route path="archive" element={<ArchiveRedirect />} />
        <Route path="trash" element={<Trash />} />
        <Route path="organize" element={<Organize />} />
        <Route
          path="knowledge"
          lazy={async () => {
            const { Knowledge } = await import("./pages/Knowledge");
            return {
              Component: () => (
                <Target>
                  <Knowledge />
                </Target>
              ),
            };
          }}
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
          lazy={async () => {
            const { Editor } = await import("./pages/Editor");
            return {
              Component: () => (
                <Target>
                  <Editor />
                </Target>
              ),
            };
          }}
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
