import "fake-indexeddb/auto";
import { openDB } from "idb";
import { describe, it, expect, vi } from "vitest";
import { findById, indexById } from "../src/lib/group-by";
import { seed } from "../src/data/seed";
import { folderRoute, noteFolderRoute, sectionRoute } from "../src/lib/routes";
import {
  applyCommand,
  execute,
  loadLibrary,
  putDraft,
  getDraft,
  clearDemoDraft,
  restoreDemo,
} from "../src/data/repository";
import {
  findNote,
  newNote,
  noteTree,
  noteLookup,
  mergeNotePage,
  notesById,
  validateFolder,
  descendants,
  taskFilter,
  searchNotes,
  folderPath,
} from "../src/lib/domain";
import { addTag, noteTags, tagChanges } from "../src/lib/tags";
import { normalizeAppearance } from "../src/hooks/appearance";
import { richDocument } from "../src/lib/rich-document";
describe("目录和笔记不变量", () => {
  it("目录链接保留已编码的标识和笔记所属分区的根目录", () => {
    expect(sectionRoute("inbox")).toBe("/inbox");
    expect(sectionRoute("inbox", "child")).toBe("/sections/inbox/folders/child");
    expect(sectionRoute("life")).toBe("/sections/life/folders/root");
    expect(folderRoute("work", "x%2Fy")).toBe("/sections/work/folders/x%2Fy");
    expect(folderRoute("study", "favorites")).toBe("/sections/study/folders/favorites");
    expect(noteFolderRoute({ section: "inbox", folderId: null })).toBe("/sections/inbox/folders/root");
    expect(noteFolderRoute({ section: "work", folderId: "" })).toBe("/sections/work/folders/root");
    expect(noteFolderRoute({ section: "life", folderId: "child" })).toBe("/sections/life/folders/child");
  });
  it("标签操作按原名称对齐标识，只对界面追加的标签去重", () => {
    const note = {
      tags: ["星空", "A", "a", "星空"],
      tagIds: ["x", "upper", "lower", "y"],
    };
    const next = ["a", "A ", "水星", "水星"];
    expect(tagChanges(note, next)).toEqual({
      remove_tag_ids: ["x", "upper", "y"],
      new_tag_names: ["A ", "水星", "水星"],
    });
    expect(tagChanges(note, [])).toEqual({ remove_tag_ids: note.tagIds, new_tag_names: [] });
    expect(addTag(note.tags, "A")).toEqual(["星空", "A", "a"]);
    expect(addTag(note.tags, "b")).toEqual(["星空", "A", "a", "b"]);
    expect(note.tags).toEqual(["星空", "A", "a", "星空"]);
    expect(next).toEqual(["a", "A ", "水星", "水星"]);
  });
  it("标签标识缺失或错位时仍要求重新读取", () => {
    for (const tagIds of [undefined, [], ["one", "extra"]])
      expect(() => tagChanges({ tags: ["A"], tagIds }, ["A"])).toThrow("请重新读取标签");
  });
  it("标签建议按首次出现排序并保留大小写，下一次读取反映编辑", () => {
    const notes = [{ tags: ["T", "星空", "T"] }, { tags: ["星空", "t"] }];
    expect(noteTags(notes)).toEqual(["T", "星空", "t"]);
    notes[0].tags.splice(0, 3, "修改");
    expect(noteTags(notes)).toEqual(["修改", "星空", "t"]);
    expect(noteTags([])).toEqual([]);
  });
  it("在目标目录创建空白笔记，导入与引用保留指定的标题及正文", () => {
    const at = "2026-01-02T01:02:03.004Z";
    const blank = newNote("a", "study", "folder", { at });
    expect(blank).toEqual({
      id: "a",
      title: "未命名笔记",
      body: "",
      section: "study",
      folderId: "folder",
      tags: [],
      pinned: false,
      favorite: false,
      revision: 1,
      createdAt: at,
      updatedAt: at,
    });
    const imported = newNote("b", "inbox", null, {
      title: "笔记（导入）",
      body: " 前后换行\n",
    });
    expect(imported).toMatchObject({
      id: "b",
      section: "inbox",
      folderId: null,
      title: "笔记（导入）",
      body: " 前后换行\n",
    });
    expect(imported.tags).not.toBe(blank.tags);
    expect(newNote("c", "life", null, { title: "" }).title).toBe("");
  });
  it("拒绝把目录移进自身的后代", () => {
    const d = seed();
    expect(() =>
      validateFolder(d.folders, { ...d.folders[0], parentId: "f-ui" }),
    ).toThrow("自身");
  });
  it("目录乱序、缺父节点和环不会改变路径边界，重新排序不会复用错误目录", () => {
    const f = (id: string, parentId: string | null) =>
      ({ id, name: id.toUpperCase(), parentId, section: "work" as const });
    const folders = [f("c", "b"), f("a", "c"), f("b", "a"), f("d", "missing")];
    expect(folderPath(folders, "b", "work")).toBe("工作 / C / A / B");
    expect(descendants(folders, "a")).toEqual(new Set(["a", "b", "c"]));
    expect(folderPath(folders, "d", "work")).toBe("工作 / D");
    expect(folderPath(folders, "missing", "work")).toBe("工作");
    folders.reverse();
    folders[0] = { ...folders[0], name: "别名", parentId: "c" };
    expect(folderPath(folders, "d", "work")).toBe("工作 / A / B / C / 别名");
    expect(folderPath(folders, "b", "work")).toBe("工作 / C / A / B");
  });
  it("目录和问答保留不同的搜索顺序、隐藏项、归档范围和祖先", () => {
    const section = "work";
    const child = newNote("a", section, "f", { title: "日志" });
    const archived = { ...newNote("b", section, "g", { title: "旧稿" }), archivedAt: "2026-01-01" };
    const data = {
      folders: [
        { id: "g", name: "项目", section: "work" as const, parentId: null },
        { id: "f", name: "维护", section: "work" as const, parentId: "g" },
      ],
      notes: [child, archived, newNote("c", "life", null, { title: "日志" })],
    };
    const hidden = new Set(["a", "f"]);
    const tree = noteTree(data, "", { section, hidden });
    expect(tree.matches).toEqual([]);
    expect(tree.shown.map((f) => f.id)).toEqual(["g"]);
    expect(tree.populated).toEqual(new Set(["g", "f"]));
    const found = noteTree(data, "维护 / 日志", { section, hidden });
    expect(found.matches).toEqual([child]);
    expect(found.shown).toEqual(data.folders);
    expect(noteTree(data, "日志 工作", { section }).matches).toEqual([]);
    expect(noteTree(data, "日志 工作", {}).matches).toEqual([child]);
    expect(noteTree(data, "旧稿", {}).matches).toEqual([]);
    expect(noteTree(data, "旧稿", { includeArchived: true }).matches).toEqual([archived]);
    data.folders[1].name = "排查";
    expect(noteTree(data, "排查 / 日志", { section }).notePath(child)).toBe("工作 / 项目 / 排查 / 日志");
  });

  it("拒绝同层重名，允许不同父目录下同名", () => {
    const d = seed();
    expect(() =>
      validateFolder(d.folders, {
        id: "x",
        name: "GuLuNote",
        section: "work",
        parentId: null,
      }),
    ).toThrow("同名");
    expect(() =>
      validateFolder(d.folders, {
        id: "x",
        name: "GuLuNote",
        section: "work",
        parentId: "f-work",
      }),
    ).not.toThrow();
  });
  it("另一页已删除的演示目录不因过期操作而重建", () => {
    const data = seed();
    const folder = { ...data.folders[0], name: "延迟改名" };
    const after = applyCommand(data, { type: "folder.delete", id: folder.id });
    expect(() => applyCommand(after, { type: "folder.save", folder })).toThrow("目录已变化");
    expect(after.folders.some((f) => f.id === folder.id)).toBe(false);
    const create = { type: "folder.save", create: true, folder } as const;
    expect(() => applyCommand(data, create)).toThrow("目录已变化");
    expect(applyCommand(after, create).folders).toContainEqual(folder);
  });
  it("跨分区移动目录保留身份并连带移动子树与笔记", () => {
    const d = seed();
    const n = applyCommand(d, {
      type: "folder.save",
      folder: { ...d.folders[0], section: "study" },
    });
    expect(n.notes.find((n) => n.id === "note-2")?.section).toBe("study");
    expect(n.folders.find((f) => f.id === "f-ui")?.section).toBe("study");
    expect(d.folders[0].section).toBe("work");
  });
  it("修改演示数据保留先前快照，切换事项或目录不污染旧版本", () => {
    const start = seed();
    start.notes[0].favorite = true;
    const before = structuredClone(start);
    const edited = applyCommand(start, {
      type: "note.content",
      id: start.notes[0].id,
      title: " 手动 ",
      body: "新内容",
      manual: true,
    });
    const first = structuredClone(edited);
    const renamed = applyCommand(edited, {
      type: "note.rename",
      id: edited.notes[0].id,
      title: "  ",
    });
    expect(renamed.notes[0].title).toBe("未命名笔记");
    const task = start.tasks[0];
    const completed = applyCommand(start, { type: "task.complete", task, completed: !task.done });
    expect(completed.tasks[0].done).toBe(!task.done);
    const moved = applyCommand(start, {
      type: "folder.save",
      folder: { ...start.folders[0], section: "study" },
    });
    expect(moved.folders[0].section).toBe("study");
    expect(start).toEqual(before);
    expect(edited).toEqual(first);
    expect(edited.versions[0].title).toBe("手动");
    expect(edited.versions[0].body).toBe("新内容");
  });
  it("移入待整理取消收藏，元数据不改正文时间", () => {
    const d = seed();
    d.notes[0].favorite = true;
    const n = applyCommand(d, {
      type: "note.meta",
      id: "note-1",
      patch: { section: "inbox", folderId: null },
    });
    expect(n.notes[0].favorite).toBe(false);
    expect(n.notes[0].updatedAt).toBe(d.notes[0].updatedAt);
  });
  it("自动保存无快照，手动保存去重并保持历史限额", () => {
    let d = seed();
    d.preferences.historyLimit = 2;
    d = applyCommand(d, {
      type: "note.content",
      id: "note-1",
      title: "A",
      body: "a",
      manual: false,
    });
    expect(d.versions).toHaveLength(0);
    for (const body of ["a", "a", "b", "c"])
      d = applyCommand(d, {
        type: "note.content",
        id: "note-1",
        title: "A",
        body,
        manual: true,
      });
    expect(d.versions.map((v) => v.body)).toEqual(["c", "b"]);
  });
  it("历史恢复只覆盖标题正文，不改变标签目录", () => {
    let d = seed();
    d = applyCommand(d, {
      type: "note.content",
      id: "note-1",
      title: "版本",
      body: "原文",
      manual: true,
    });
    d = applyCommand(d, {
      type: "note.meta",
      id: "note-1",
      patch: { tags: ["新标签"] },
    });
    d = applyCommand(d, {
      type: "note.content",
      id: "note-1",
      title: "新标题",
      body: "更改",
      manual: false,
    });
    d = applyCommand(d, {
      type: "history.restore",
      id: "note-1",
      versionId: d.versions[0].id,
    });
    expect(d.notes[0].body).toBe("原文");
    expect(d.notes[0].tags).toEqual(["新标签"]);
    expect(d.notes[0].folderId).toBe("f-knowledge");
    expect(d.versions).toHaveLength(1);
  });
  it("笔记删除后拒绝旧草稿提交，不复活笔记", () => {
    const d = applyCommand(seed(), { type: "note.delete", id: "note-1" });
    expect(() =>
      applyCommand(d, {
        type: "note.content",
        id: "note-1",
        title: "旧",
        body: "旧",
        manual: false,
      }),
    ).toThrow("已删除");
  });
  it("删除目录连带子树，完整路径可计算", () => {
    const d = seed();
    expect([...descendants(d.folders, "f-work")]).toEqual(["f-work", "f-ui"]);
    expect(folderPath(d.folders, "f-ui", "work")).toBe(
      "工作 / GuLuNote / 界面与交互",
    );
    const n = applyCommand(d, { type: "folder.delete", id: "f-work" });
    expect(n.folders.find((f) => f.id === "f-ui")).toBeUndefined();
    expect(n.notes.find((n) => n.id === "note-2")).toBeUndefined();
  });
});
describe("检索、计划与原文保护", () => {
  it("分页重叠时保留首次位置和最新内容，前一份快照不随合并变化", () => {
    const a = { id: "a", revision: 1 };
    const b = { id: "b", revision: 2 };
    const latest = { ...a, revision: 3 };
    const previous = indexById([a, b]);
    const current = indexById([a, b], [latest, b]);
    expect([...current.values()]).toEqual([latest, b]);
    expect(current.get("a")).toBe(latest);
    expect(previous.get("a")).toBe(a);
  });

  it("小范围同步和完整目录都读取本页最后一个版本，不沿用旧页结果", () => {
    const [a, b] = seed().notes;
    const newer = { ...a, revision: 77 };
    const rows = [a, b, newer], wanted = new Set([a.id, "gone"]);
    const old = noteLookup(rows, wanted);
    expect(old.get(a.id)).toBe(newer);
    expect(old.has("gone")).toBe(false);
    expect(notesById(rows).get(b.id)).toBe(b);
    expect(noteLookup(rows, wanted).get(a.id)).toBe(newer);
    expect(noteLookup([newer, b, a], wanted).get(a.id)).toBe(a);
    expect(noteLookup([b], wanted).has(a.id)).toBe(false);
    expect(old.get(a.id)).toBe(newer);
  });

  it("单篇查找只读到第一条匹配，换页、替换和批量查找仍按各自快照读取", () => {
    const [a, b, c] = seed().notes;
    const before = vi.fn(() => a.id);
    const after = vi.fn(() => c.id);
    const rows = [
      { ...a, get id() { return before(); } },
      b,
      { ...c, get id() { return after(); } },
    ];
    expect(findNote(rows, b.id)).toBe(b);
    rows[1] = { ...b, title: "替换" };
    expect(findNote(rows, b.id)).toBe(rows[1]);
    expect(before).toHaveBeenCalledTimes(1);
    expect(after).not.toHaveBeenCalled();
    rows.shift();
    expect(findNote(rows, b.id)).toBe(rows[0]);
    expect(findNote([b, a], b.id)).toBe(b);
    expect(findNote(undefined, b.id)).toBeUndefined();
    expect(findNote(rows, undefined)).toBeUndefined();
    const pages = [b, a, rows[0]];
    expect(findNote(pages, b.id, "batch")).toBe(b);
    expect(notesById(pages).get(b.id)).toBe(rows[0]);
    pages.reverse();
    expect(findNote(pages, b.id)).toBe(rows[0]);
    expect(findNote(pages, "missing", "batch")).toBeUndefined();
  });

  it("只读目录索引按列表快照隔离，重复笔记展示最后一份内容", () => {
    const [a, b] = seed().notes;
    const renamed = { ...a, title: "新名称" };
    const rows = [a, b, renamed];
    const catalog = notesById(rows);
    expect(notesById(rows)).toBe(catalog);
    expect(catalog.get(a.id)).toBe(renamed);
    expect(findNote(rows, a.id)).toBe(a);
    expect(findNote([renamed], a.id)).toBe(renamed);
    expect(findNote([a, b], "missing")).toBeUndefined();
    expect(notesById([a, b]).get(a.id)).toBe(a);
    const writable = indexById(rows);
    writable.delete(a.id);
    expect(notesById(rows).get(a.id)).toBe(renamed);
  });

  it("重叠分页只采纳更高修订，已展示的目录和正文保持独立", () => {
    const [a, b, c] = seed().notes;
    const loaded = { ...a, revision: "9007199254740992", body: "原文" };
    const original = [a, b, loaded];
    const before = notesById(original);
    const equal = { ...loaded, body: "" };
    const kept = mergeNotePage(original, [equal, a], () => {
      throw Error("旧行不应检查缓存");
    });
    expect(kept).toEqual([loaded, b]);
    expect(kept[0]).toBe(loaded);
    expect(notesById(kept)).toBe(before);

    const fresh = { ...equal, revision: "9007199254740993" };
    const snapshot = mergeNotePage(kept, [c, fresh, equal], (n) => n.id === a.id);
    expect(snapshot).toEqual([
      { ...fresh, cached: true },
      b,
      { ...c, cached: false },
    ]);
    expect(notesById(snapshot).get(a.id)).toBe(snapshot[0]);
    expect(before.get(a.id)).toBe(loaded);
    expect(before.has(c.id)).toBe(false);
    expect(loaded.body).toBe("原文");
    expect(fresh.cached).toBe(equal.cached);
  });

  it("按位置查找附件保留首次匹配，替换、删除和改序后不会返回旧行", () => {
    const first = { id: "a", name: "原件" };
    const rows = [first, { id: "a", name: "副本" }, { id: "b", name: "目录" }];
    expect(findById(rows, "a")).toBe(first);
    rows[0] = { id: "a", name: "更新" };
    expect(findById(rows, "a")).toBe(rows[0]);
    rows.reverse();
    expect(findById(rows, "b")).toBe(rows[0]);
    rows.shift();
    expect(findById(rows, "b")).toBeUndefined();
    expect(findById(rows, null)).toBeUndefined();
  });

  it("重复行调序后仍按当前位置取第一条，即使旧位置的编号仍然匹配", () => {
    const second = { id: "a", name: "第二条" };
    const rows = [{ id: "b", name: "其他" }, { id: "a", name: "第一条" }, second];
    expect(findById(rows, "a")).toBe(rows[1]);
    rows.reverse();
    expect(findById(rows, "a")).toBe(second);
  });

  it("中文短词、下划线、C++ 与 WBC 精确词可检索", () => {
    const notes = seed().notes;
    notes[0].body = "保存 C++ run_id WBC";
    for (const q of ["保存", "C++", "run_id", "WBC"])
      expect(searchNotes(notes, q).map((n) => n.id)).toContain("note-1");
    expect(searchNotes(notes, "C++ missing")).toHaveLength(0);
  });
  it("多词标题与正文分别计分，同分稳定，空查找保留顺序", () => {
    const source = seed().notes[0];
    const notes = [
      { ...source, id: "a", title: "问答", body: "Text" },
      { ...source, id: "b", title: "问答 Text", body: "问答" },
      { ...source, id: "c", title: "问答", body: "问答文本" },
      { ...source, id: "d", title: "TEXT", body: "问答" },
    ];
    expect(searchNotes(notes, "问答 tExt").map((n) => n.id)).toEqual(["b", "a", "d"]);
    expect(searchNotes(notes, "text 问答 TEXT").map((n) => n.id)).toEqual(["b", "d", "a"]);
    expect(searchNotes(notes, "  ")).toEqual(notes);
    expect(notes[0].id).toBe("a");
  });
  it("今天只包含日事项，不把年度与未定日期塞入今天", () => {
    const d = seed();
    expect(taskFilter("day", d.tasks[0].date)(d.tasks[3])).toBe(false);
    expect(taskFilter("day")(d.tasks[2])).toBe(false);
    expect(taskFilter("day", d.tasks[0].date)(d.tasks[0])).toBe(true);
    expect(taskFilter("long")(d.tasks[2])).toBe(true);
  });
  it("外观非法值回默认，题词序号保持范围", () => {
    const p = normalizeAppearance({
      transparency: 80,
      nextPhraseIndex: -1,
      backgroundId: "bad" as never,
    });
    expect(p.transparency).toBe(28);
    expect(p.nextPhraseIndex).toBe(0);
    expect(p.backgroundId).toBe("wild");
  });
  it("切富文本未编辑时能逐字拼回复杂 Markdown", () => {
    for (const raw of [
      "# 标题\n\n正文\n\n```js\nlet a = 1;\n\n//保留\n```\n\n$$E=mc^2$$",
      "---\nname: abc\n---\n\n[^x]: 脚注\n\n|A|B|\n|-|-|\n|a|b|",
      "\n\n未知 <div>HTML</div>\n",
    ])
      expect(richDocument(raw).serialize(richDocument(raw).content)).toBe(raw);
  });
});
describe("浏览器持久化", () => {
  it("旧保存回执和版本恢复不能清除另一窗口的演示草稿", async () => {
    const id = "note-peer";
    const input = { title: "标题", body: "当前正文" };
    for (const peer of [{ ...input, title: "新标题" }, { ...input, body: "新正文" }]) {
      await putDraft(id, peer.title, peer.body);
      const before = await getDraft(id);
      expect(before).toMatchObject(peer);
      await clearDemoDraft(id, input);
      expect(await getDraft(id)).toEqual(before);
      await clearDemoDraft(id, peer);
      expect(await getDraft(id)).toBeUndefined();
    }
  });

  it("演示库首次读取遇到另一窗口写入时不会用示例覆盖它", async () => {
    const other = await loadLibrary();
    other.notes[0].body = "另一窗口刚保存的正文";
    const peer = await openDB("gulunote-front-v1");
    await peer.clear("library");
    const get = IDBObjectStore.prototype.get;
    let write: Promise<IDBValidKey> | undefined;
    const read = vi.spyOn(IDBObjectStore.prototype, "get").mockImplementationOnce(
      function (this: IDBObjectStore, key) {
        const request = get.call(this, key);
        write = peer.put("library", other, "state");
        return request;
      },
    );
    try {
      await loadLibrary();
      expect(await write).toBe("state");
      expect(await loadLibrary()).toEqual(other);
    } finally {
      read.mockRestore();
      peer.close();
    }
  });

  it("恢复演示备份时清除草稿失败会回滚笔记和草稿", async () => {
    const before = await loadLibrary();
    await putDraft("keep", "标题", "草稿");
    const after = seed();
    after.notes[0].body = "备份内的正文";
    const clear = vi.spyOn(IDBObjectStore.prototype, "clear").mockImplementationOnce(() => {
      throw Error("clear failed");
    });
    try {
      await expect(restoreDemo(after)).rejects.toThrow("clear failed");
      expect(await loadLibrary()).toEqual(before);
      expect((await getDraft("keep"))?.body).toBe("草稿");
    } finally {
      clear.mockRestore();
    }
  });

  it("实际执行后重新读取仍保留笔记，恢复备份清除旧草稿", async () => {
    const d = await loadLibrary();
    await execute({
      type: "note.content",
      id: d.notes[0].id,
      title: "保存验证",
      body: "持久正文",
      manual: true,
    });
    const reloaded = await loadLibrary();
    expect(reloaded.notes[0].body).toBe("持久正文");
    expect(reloaded.versions[0].body).toBe("持久正文");
    await putDraft("note-1", "旧草稿", "旧");
    await restoreDemo(seed());
    expect(await getDraft("note-1")).toBeUndefined();
  });
});

it("跨月与跨年的周计划按实际周期重叠显示", () => {
  const task = {
    ...seed().tasks[0],
    period: "week" as const,
    date: "2025-12-29",
  };
  expect(taskFilter("month", "2026-01-01")(task)).toBe(true);
  expect(taskFilter("year", "2026-01-01")(task)).toBe(true);
  expect(taskFilter("day", "2026-01-01")(task)).toBe(false);
});

it("keeps every demo link across independent completion and explicit edits", async () => {
  const { taskLinks, taskDiff, taskRequest, taskCompletion } = await import(
    "../src/data/tasks"
  );
  const data = seed();
  const task = data.tasks[0];
  const extra = data.notes.find((n) => n.id !== task.noteId)!;
  const edited = applyCommand(data, {
    type: "task.patch",
    task,
    add: [extra.id, extra.id],
  });
  const row = edited.tasks[0];
  const done = applyCommand(edited, {
    type: "task.complete",
    task: row,
    completed: true,
  }).tasks[0];
  expect(taskLinks(done).map((e) => e.note_id)).toEqual([
    task.noteId,
    extra.id,
  ]);
  expect(taskDiff(row, done)).toEqual({});
  expect(taskCompletion(done)).toEqual({ type: "task.complete", task: done, completed: false });
  expect(taskCompletion(done, true)).toEqual({ type: "task.complete", task: done, completed: true });
  expect(taskCompletion(row, false)).toEqual({ type: "task.complete", task: row, completed: false });
  expect(applyCommand(edited, taskCompletion(row)).tasks[0]).toEqual(done);
  const origin = {
    ...row,
    scope: { library_id: "lib", library_epoch: "epoch" },
    editToken: "proof",
  };
  const move = taskRequest({
    type: "task.patch",
    task: origin,
    fields: taskDiff(row, { ...row, period: "none", date: "" }),
  });
  expect(JSON.parse(JSON.stringify(move.body)).fields).toEqual({
    plan_kind: "none",
    plan_start: null,
  });
  expect(() =>
    taskRequest({ type: "task.complete", task: done, completed: false }),
  ).toThrow();
});
