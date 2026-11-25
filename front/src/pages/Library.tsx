import { DirectoryTransfer } from "../components/DirectoryTransfer";
import {
  api,
  pinOfflineFolder,
  unpinOfflineFolder,
  offlinePins,
} from "../data/server";
import { resolveCreated } from "../data/repository";
import { useState, useEffect } from "react";
import { useNavigate, useParams, useLocation } from "react-router-dom";
import { useLibrary } from "../data/context";
import { type Section, sectionNames, uid } from "../data/types";
import { folderPath } from "../lib/domain";
import { FolderTree } from "../components/FolderTree";
export { FolderSelect } from "../components/FolderPicker";
import {
  ResizeHandle,
  usePanelWidth,
  useAvailableWidth,
} from "../components/ResizeHandle";
import { PageHead, Icon } from "../components/Primitives";
import { NoteList } from "../components/NoteList";
export function Library() {
  const { data, run, notify, replace } = useLibrary();
  const { section: raw, folderId: folderRaw } = useParams();
  const location = useLocation(),
    navigate = useNavigate();
  const archivedOnly = location.pathname === "/archive";
  const all = location.pathname === "/library" || archivedOnly;
  const [legacyIds, setLegacyIds] = useState<string[]>([]);
  useEffect(() => {
    if (archivedOnly)
      void api("/ai/organization/legacy-archive")
        .then((r) => setLegacyIds(r.note_ids))
        .catch(() => notify("旧资料清单暂时无法读取，请到全部笔记查看"));
  }, [archivedOnly]);
  const section: Section =
    location.pathname === "/inbox"
      ? "inbox"
      : raw && raw in sectionNames
        ? (raw as Section)
        : "work";
  const folderId = folderRaw || "root",
    d = data!;
  const [sort, setSort] = useState("time"),
    [showTree, setShowTree] = useState(false),
    [limit, setLimit] = useState(30);
  const availableWidth = useAvailableWidth(".workspace");
  const [width, setWidth] = usePanelWidth(
    "folders",
    210,
    150,
    Math.max(150, Math.min(440, availableWidth - 360)),
  );
  const [transfer, setTransfer] = useState<"import" | "export" | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [anchor, setAnchor] = useState<string>();
  const [cacheBusy, setCacheBusy] = useState(false),
    [pinnedOffline, setPinnedOffline] = useState(false);
  const current = d.folders.find((f) => f.id === folderId);
  useEffect(() => {
    void offlinePins().then((p) =>
      setPinnedOffline(
        p.some(
          (p) => p.section === section && p.folderId === (current?.id || null),
        ),
      ),
    );
  }, [section, current?.id]);
  const rows = d.notes
    .filter((n) => (archivedOnly ? legacyIds.includes(n.id) : true))
    .filter(
      (n) =>
        all ||
        (n.section === section &&
          (folderId === "favorites"
            ? n.favorite
            : folderId === "root" || n.folderId === folderId)),
    )
    .sort(
      (a, b) =>
        Number(b.pinned) - Number(a.pinned) ||
        (sort === "time"
          ? b.updatedAt.localeCompare(a.updatedAt)
          : a.title.localeCompare(b.title, "zh")),
    );
  useEffect(() => {
    setSelected([]);
    setAnchor(undefined);
  }, [folderId, section, archivedOnly]);
  const visibleIds = rows.map((n) => n.id).join(",");
  useEffect(() => {
    setSelected((old) => old.filter((id) => rows.some((n) => n.id === id)));
  }, [visibleIds]);
  const children =
    all || folderId === "favorites"
      ? []
      : d.folders.filter(
          (f) => f.section === section && f.parentId === (current?.id || null),
        );
  const create = async () => {
    const id = uid();
    try {
      await run({
        type: "note.create",
        note: {
          id,
          title: "未命名笔记",
          body: "",
          section: all ? "inbox" : section,
          folderId: current?.id || null,
          tags: [],
          favorite: false,
          pinned: false,
          revision: 1,
          createdAt: new Date().toISOString(),
          updatedAt: new Date().toISOString(),
        },
      });
      navigate("/notes/" + resolveCreated(id));
    } catch {
      /* 全局保留错误。 */
    }
  };
  return (
    <section className="content-panel">
      <PageHead
        kicker=""
        title={
          archivedOnly
            ? "旧归档资料"
            : all
              ? "全部笔记"
              : current?.name || sectionNames[section]
        }
        description={`${rows.length} 篇笔记`}
        action={
          <div className="action-row">
            {!all && folderId !== "favorites" && (
              <>
                <button
                  className="secondary"
                  onClick={() => setTransfer("import")}
                >
                  导入笔记
                </button>
                <button
                  className="secondary"
                  onClick={() => setTransfer("export")}
                >
                  导出目录
                </button>
              </>
            )}
            {!all && section !== "inbox" && folderId !== "favorites" && (
              <button
                className="secondary"
                onClick={() =>
                  void api("/sections")
                    .then((r) => {
                      const root = r.items.find(
                        (s: any) => s.code === section,
                      )?.root_folder_id;
                      navigate("/knowledge?project=" + (current?.id || root));
                    })
                    .catch((e) => notify(e.message))
                }
              >
                接续这个目录
              </button>
            )}
            <button className="primary" onClick={() => void create()}>
              <Icon name="plus" />
              新建笔记
            </button>
          </div>
        }
      />
      {transfer && (
        <DirectoryTransfer
          key={`${section}:${folderId}:${transfer}`}
          section={section}
          folderId={current?.id || null}
          mode={transfer}
          onClose={() => setTransfer(null)}
        />
      )}
      {archivedOnly && (
        <p>
          旧归档资料已恢复到原目录。可使用 AI 归类重新整理，正文与引用保留。
        </p>
      )}
      {!all && (
        <button
          className="secondary mobile-folder-toggle"
          onClick={() => setShowTree(!showTree)}
        >
          选择目录
        </button>
      )}
      <div
        className={all ? "" : "folder-layout"}
        style={
          all
            ? undefined
            : { gridTemplateColumns: `${width}px 6px minmax(0,1fr)` }
        }
      >
        {!all && (
          <>
            <aside className={`folder-tree ${showTree ? "expanded" : ""}`}>
              <FolderTree
                key={section}
                section={section}
                currentId={folderId}
              />
            </aside>
            <ResizeHandle
              label="调整目录宽度"
              value={width}
              onChange={setWidth}
              min={150}
              max={440}
              reset={210}
            />
          </>
        )}
        <div className="library-content">
          <div className="list-toolbar">
            {" "}
            {!all && folderId !== "favorites" && (
              <button
                className="secondary"
                disabled={cacheBusy}
                onClick={() => {
                  setCacheBusy(true);
                  void (
                    pinnedOffline
                      ? unpinOfflineFolder(section, current?.id || null).then(
                          () => setPinnedOffline(false),
                        )
                      : pinOfflineFolder(section, current?.id || null).then(
                          (d) => {
                            replace(d);
                            setPinnedOffline(true);
                            notify(
                              "该目录已固定离线缓存，之后的内容变化会在联网时更新缓存",
                            );
                          },
                        )
                  )
                    .catch((e) => notify(e.message))
                    .finally(() => setCacheBusy(false));
                }}
              >
                {cacheBusy
                  ? "正在缓存正文…"
                  : pinnedOffline
                    ? "取消离线固定"
                    : "固定离线缓存"}
              </button>
            )}
            <button
              className="secondary"
              onClick={() => setSelected(rows.slice(0, 20).map((n) => n.id))}
            >
              选择本页（最多 20 篇）
            </button>
            {selected.length > 0 && (
              <>
                <span>已选 {selected.length} 篇</span>
                <button
                  className="primary"
                  onClick={() =>
                    navigate(`/organize?notes=${selected.join(",")}`)
                  }
                >
                  整理选中笔记
                </button>
                <button className="text-button" onClick={() => setSelected([])}>
                  取消选择
                </button>
              </>
            )}
            <span>
              {all
                ? "所有分区"
                : folderPath(d.folders, current?.id || null, section)}
            </span>
            <select
              className="secondary"
              aria-label="笔记排序"
              value={sort}
              onChange={(e) => setSort(e.target.value)}
            >
              <option value="time">修改时间 ↓</option>
              <option value="title">标题 A–Z</option>
            </select>
          </div>
          {!rows.length && (
            <div className="child-folders">
              {children.map((f) => (
                <button
                  className="secondary"
                  key={f.id}
                  onClick={() =>
                    navigate(`/sections/${section}/folders/${f.id}`)
                  }
                >
                  <Icon name="folder" />
                  {f.name}
                </button>
              ))}
            </div>
          )}
          <div className="note-list">
            <NoteList
              selected={selected}
              onSelect={(id, range) => {
                let ids = [id];
                if (range && anchor) {
                  const start = rows.findIndex((n) => n.id === anchor),
                    end = rows.findIndex((n) => n.id === id);
                  if (start >= 0 && end >= 0)
                    ids = rows
                      .slice(Math.min(start, end), Math.max(start, end) + 1)
                      .map((n) => n.id);
                }
                setSelected((old) => {
                  if (!old.includes(id) && new Set([...old, ...ids]).size > 20)
                    notify(
                      "每批最多选择 20 篇；请先处理当前选择，再继续下一批。",
                    );
                  return old.includes(id) && !range
                    ? old.filter((n) => n !== id)
                    : [...new Set([...old, ...ids])].slice(0, 20);
                });
                setAnchor(id);
              }}
              notes={rows.slice(0, limit)}
              showActions
              empty={
                children.length
                  ? "本层没有笔记，可打开上方的子文件夹。"
                  : "还没有笔记。可直接新建或从设置中导入。"
              }
            />
          </div>
          {rows.length > limit && (
            <button
              className="text-button"
              onClick={() => setLimit(limit + 30)}
            >
              加载更多
            </button>
          )}
        </div>
      </div>
    </section>
  );
}
