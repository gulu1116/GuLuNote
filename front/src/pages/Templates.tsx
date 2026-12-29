import { ask } from "../lib/confirm";
import { useEffect, useState, useRef } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { api, capabilities } from "../data/session";
import { writeRecoverable } from "../data/requests";
import { savePendingEditor } from "../data/pending-editor";
import { expected, type Proof } from "../captures/client";
import { useLibrary } from "../data/context";
import { PageHead, Icon } from "../components/Primitives";
import { MarkdownView } from "../components/MarkdownView";
import "../styles/projects.css";

const kinds = { note: "笔记", project: "项目", task: "任务", area: "领域" };
type Kind = keyof typeof kinds;
type Step = { title: string; offset: number; day?: string; skip?: boolean };
type Template = {
  kind: Kind;
  title: string;
  body: string;
  steps: Step[];
  id?: string;
  revision?: number;
  folder_id?: string | null;
};
type Board = {
  items: Template[];
  folders: { id: string; name: string; parent_id: string }[];
  proof: Proof;
  today: string;
  nearest?: string;
};
type Note = Proof & { markdown: string; title: string };
const samples: Template[] = [
  {
    kind: "note",
    title: "会议纪要",
    body: "# {{title}}\n\n{{today}}\n\n## 讨论要点\n\n## 决定与后续\n",
    steps: [],
  },
  {
    kind: "project",
    title: "版本发布",
    body: "## 验收标准\n\n- [ ] 记录验收结果",
    steps: [
      { title: "需求核对", offset: 0 },
      { title: "实现", offset: 1 },
      { title: "回归", offset: 3 },
      { title: "发布记录", offset: 5 },
    ],
  },
  { kind: "task", title: "复查", body: "确认本次变更与预期一致。", steps: [] },
  {
    kind: "area",
    title: "持续学习",
    body: "写下希望长期坚持的方向和下一步计划。",
    steps: [],
  },
];
function shift(day: string, offset: number) {
  if (!day) return "";
  const d = new Date(day + "T00:00:00Z");
  d.setUTCDate(d.getUTCDate() + offset);
  return Number.isFinite(+d) ? d.toISOString().slice(0, 10) : "";
}
function render(body: string, title: string, today: string) {
  let fence = "";
  return body
    .split("\n")
    .map((line) => {
      const start = line.match(/^ {0,3}(```+|~~~+)/)?.[1];
      if (start) {
        if (!fence) fence = start;
        else if (start.startsWith(fence)) fence = "";
        return line;
      }
      if (fence || line.startsWith("    ")) return line;
      return line.replace(
        /`[^`]*`|\{\{(title|today|project\.name)\}\}/g,
        (raw, key) => (!key ? raw : key === "today" ? today : title),
      );
    })
    .join("\n");
}
export default function Templates() {
  const [params] = useSearchParams(),
    folder = params.get("folder");
  const [board, set] = useState<Board>(),
    [entry, select] = useState<Template>();
  const [term, search] = useState(""),
    [edit, mode] = useState(false),
    [writing, writeBody] = useState(false),
    [error, fail] = useState("");
  const [busy, lock] = useState(false),
    [note, preview] = useState<Note>(),
    [replace, overwrite] = useState(false);
  const [start, base] = useState(""),
    [end, deadline] = useState(""),
    [target, choose] = useState("");
  const go = useNavigate(),
    { data, reload, notify } = useLibrary();
  const noteRequest = useRef(0);
  const load = () =>
    api<Board>(
      "/templates" + (folder ? "?folder_id=" + encodeURIComponent(folder) : ""),
    );
  function open(item: Template, modify: boolean, b: Board) {
    select({
      ...item,
      folder_id:
        (!modify && item.kind === "note" && folder) || item.folder_id || null,
    });
    mode(modify);
    writeBody(modify);
    fail("");
    base(b.today);
    deadline("");
    preview(undefined);
    choose("");
    overwrite(false);
    noteRequest.current++;
  }
  useEffect(() => {
    let live = true;
    load()
      .then((b) => {
        if (!live) return;
        set(b);
        const nearest = b.items.find((t) => t.id === b.nearest);
        if (nearest) open(nearest, false, b);
      })
      .catch(() => fail("无法读取模板，请确认已启用并连接笔记库。"));
    return () => {
      live = false;
    };
  }, [folder]);
  async function chooseNote(id: string) {
    const req = ++noteRequest.current;
    choose(id);
    preview(undefined);
    overwrite(false);
    fail("");
    if (!id) return;
    try {
      await savePendingEditor(id);
      const row = await api<Note>("/notes/" + id);
      if (req === noteRequest.current) preview(row);
    } catch {
      if (req === noteRequest.current) fail("请先保存原笔记并重新选择。");
    }
  }
  const t = entry;
  const text = render(
    t?.body ?? "",
    note?.title || t?.title || "",
    board?.today || "",
  );
  const update = (fields: Partial<Template>) =>
    t && select({ ...t, ...fields });
  const step = (index: number, fields: Partial<Step>) =>
    update({
      steps: t?.steps.map((s, i) => (i === index ? { ...s, ...fields } : s)),
    });
  async function submit() {
    if (!t || !board || busy || (target && !note)) return;
    if (
      replace &&
      !(await ask({
        title: "替换正文",
        message: "替换前会保存可恢复的原稿。确认使用模板替换正文？",
        confirm: "替换正文",
        danger: true,
      }))
    )
      return;
    lock(true);
    fail("");
    try {
      if (note) await savePendingEditor(note.id);
      const project = t.kind === "project";
      const payload = {
        ...expected(board.proof),
        action: edit ? "publish" : "apply",
        kind: t.kind,
        id: t.id,
        title: note?.title || t.title,
        body: edit ? t.body : text,
        folder_id: t.folder_id,
        start: !edit && start ? start : null,
        end: !edit && end ? end : null,
        steps: project
          ? t.steps
              .filter((s) => edit || !s.skip)
              .map((s) => ({
                title: s.title,
                offset: s.offset,
                day: edit ? null : s.day || shift(start, s.offset),
              }))
          : [],
        note_id: note?.id,
        note_revision: note?.revision,
        note_token: note?.edit_token,
        replace,
      };
      const result = await writeRecoverable("/templates", payload, "template");
      if (edit) {
        const b = await load();
        set(b);
        select(undefined);
        notify("模板已保存");
      } else {
        await reload();
        go(
          {
            note: "/notes/",
            project: "/projects/",
            area: "/projects/areas/",
            task: "/projects/tasks/",
          }[t.kind] + result.id,
        );
      }
    } catch (e) {
      const code = (e as { code: string }).code;
      fail(
        (
          {
            NAME_CONFLICT: "已有同名模板。",
            BINDING_CONFLICT: "该目录已有同类模板，请先解除绑定。",
            FEATURE_DISABLED: "请先在设置中启用对应功能。",
            REVISION_CONFLICT: "资料已变化。请返回模板库刷新并重新预览。",
            DATE_CONFLICT: "目标日不能早于开始日。",
          } as Record<string, string>
        )[code] || "请核对输入和网络，超时可按原内容重试。",
      );
    } finally {
      lock(false);
    }
  }
  const enabled = (kind: Kind) =>
    ["note", "task"].includes(kind) || capabilities()?.projects_enabled;
  const termKey = term.trim().toLocaleLowerCase();
  const templates =
    board && !t
      ? [...board.items, ...samples].filter(
          (item) =>
            enabled(item.kind) &&
            (kinds[item.kind] + " " + item.title)
              .toLocaleLowerCase()
              .includes(termKey),
        )
      : [];
  return (
    <section className="content-panel pj template-page">
      <PageHead
        kicker="工作空间"
        title={!t ? "模板库" : edit ? "编辑模板" : "使用模板"}
        action={
          board &&
          (!t ? (
            <button
              className="primary"
              onClick={() =>
                open(
                  { title: "", kind: "note", body: "", steps: [] },
                  true,
                  board,
                )
              }
            >
              <Icon name="plus" />
              新建模板
            </button>
          ) : (
            <button
              disabled={busy}
              className="secondary"
              onClick={() => {
                select(undefined);
                fail("");
                load()
                  .then(set)
                  .catch(() => fail("刷新失败"));
              }}
            >
              返回模板库
            </button>
          ))
        }
      />
      {error && <p role="alert">{error}</p>}
      {board && !t && (
        <>
          <div className="manage-search">
            <Icon name="search" />
            <input
              type="search"
              aria-label="搜索模板"
              placeholder="搜索模板名称或类型"
              value={term}
              onChange={(e) => search(e.target.value)}
            />
          </div>
          {!templates.length && (
            <p className="inline-note" role="status">
              没有匹配的模板。
            </p>
          )}
          <div className="template-grid">
            {templates.map((item) => (
              <article key={item.id || item.kind} className="template-card">
                <div>
                  <Icon
                    name={
                      {
                        note: "book",
                        task: "calendar",
                        project: "work",
                        area: "layers",
                      }[item.kind]
                    }
                  />
                  <small>
                    {kinds[item.kind]} ·{" "}
                    {item.id ? "版本 " + item.revision : "内置"}
                  </small>
                </div>
                <h2>{item.title}</h2>
                <p>
                  {item.steps.length
                    ? item.steps.map((s) => s.title).join(" · ")
                    : item.body
                        .replace(/\{\{[^}]+\}\}|^#+\s*/gm, "")
                        .trim()
                        .replace(/\s*\n+\s*/g, " · ")
                        .slice(0, 120)}
                </p>
                <div>
                  <button
                    className="text-button"
                    onClick={() => open(item, true, board)}
                  >
                    {item.id ? "编辑" : "复制编辑"}
                  </button>
                  <button
                    className="secondary"
                    onClick={() => open(item, false, board)}
                  >
                    使用 <Icon name="arrow" />
                  </button>
                </div>
              </article>
            ))}
          </div>
        </>
      )}
      {board && t && (
        <form
          className="pj-form"
          onSubmit={(e) => {
            e.preventDefault();
            void submit();
          }}
        >
          <div className="pj-row">
            {edit && !t.id ? (
              <label>
                适用对象
                <select
                  value={t.kind}
                  onChange={(e) =>
                    update({ kind: e.target.value as Kind, folder_id: null })
                  }
                >
                  {(Object.keys(kinds) as Kind[]).filter(enabled).map((k) => (
                    <option value={k} key={k}>
                      {kinds[k]}
                    </option>
                  ))}
                </select>
              </label>
            ) : (
              <strong>{kinds[t.kind]}</strong>
            )}
            {t.kind === "note" && !edit && (
              <label>
                目标笔记
                <select
                  value={target}
                  onChange={(e) => void chooseNote(e.target.value)}
                >
                  <option value="">新建笔记</option>
                  {data?.notes.map((n) => (
                    <option key={n.id} value={n.id}>
                      {n.title}
                    </option>
                  ))}
                </select>
              </label>
            )}
            {!target && (
              <label>
                {edit ? "模板名称" : "名称"}
                <input
                  required
                  maxLength={512}
                  value={t.title}
                  onChange={(e) => update({ title: e.target.value })}
                />
              </label>
            )}
            {!target &&
              (t.kind === "note" || (edit && t.kind === "project")) && (
                <label>
                  {edit ? "绑定目录" : "保存到"}
                  <select
                    value={t.folder_id || ""}
                    onChange={(e) =>
                      update({ folder_id: e.target.value || null })
                    }
                  >
                    <option value="">{edit ? "无" : "收件箱"}</option>
                    {board.folders.map((f) => (
                      <option key={f.id} value={f.id}>
                        {f.name} · {f.id.slice(0, 5)}
                      </option>
                    ))}
                  </select>
                </label>
              )}
          </div>
          <div className="template-body-head">
            <strong>{writing ? "Markdown 正文" : "正文预览"}</strong>
            <button
              type="button"
              className="text-button"
              onClick={() => writeBody(!writing)}
            >
              <Icon name={writing ? "book" : "edit"} />
              {writing ? "预览" : "编辑正文"}
            </button>
          </div>
          {writing ? (
            <>
              <textarea
                aria-label="Markdown 正文"
                rows={7}
                value={t.body}
                onChange={(e) => update({ body: e.target.value })}
              />
              {edit && (
                <small>
                  {
                    "可用变量 {{title}} 和 {{today}}。正文中的复选框不会创建任务。"
                  }
                </small>
              )}
            </>
          ) : (
            <div className="template-preview reading-block">
              <MarkdownView
                body={(note && !replace ? note.markdown + "\n\n" : "") + text}
              />
              {!text && !note && <small>暂无正文</small>}
            </div>
          )}
          {!edit && (
            <>
              {note && (
                <>
                  <label>
                    套用方式
                    <select
                      value={replace ? "replace" : "append"}
                      onChange={(e) => overwrite(e.target.value === "replace")}
                    >
                      <option value="append">追加到末尾</option>
                      <option value="replace">替换正文</option>
                    </select>
                  </label>
                  <details>
                    <summary>当前正文</summary>
                    <p className="pj-copy">{note.markdown}</p>
                  </details>
                </>
              )}
              {["project", "task"].includes(t.kind) && (
                <div className="pj-row">
                  <label>
                    基准日
                    <input
                      type="date"
                      required
                      value={start}
                      onChange={(e) => base(e.target.value)}
                    />
                  </label>
                  {t.kind === "project" && (
                    <label>
                      目标日
                      <input
                        type="date"
                        min={start}
                        value={end}
                        onChange={(e) => deadline(e.target.value)}
                      />
                    </label>
                  )}
                </div>
              )}
            </>
          )}
          {t.kind === "project" && (
            <section>
              <h3>
                {edit
                  ? "候选任务 · 相对天数"
                  : "生成任务 · 已选 " +
                    t.steps.filter((s) => !s.skip).length +
                    " 项"}
              </h3>
              {t.steps.map((s, i) => (
                <div className="pj-row template-step" key={i}>
                  {!edit && (
                    <input
                      type="checkbox"
                      aria-label={"创建 " + s.title}
                      checked={!s.skip}
                      onChange={(e) => step(i, { skip: !e.target.checked })}
                    />
                  )}
                  <input
                    aria-label="任务名称"
                    className="pj-grow"
                    disabled={s.skip}
                    value={s.title}
                    required
                    onChange={(e) => step(i, { title: e.target.value })}
                  />
                  {edit ? (
                    <input
                      aria-label="相对天数"
                      type="number"
                      value={s.offset}
                      min={-3650}
                      max={3650}
                      onChange={(e) =>
                        step(i, { offset: Number(e.target.value) })
                      }
                    />
                  ) : (
                    <input
                      aria-label="任务日期"
                      disabled={s.skip}
                      type="date"
                      required
                      value={s.day ?? shift(start, s.offset)}
                      onChange={(e) => step(i, { day: e.target.value })}
                    />
                  )}
                  <button
                    type="button"
                    className="text-button"
                    onClick={() =>
                      update({ steps: t.steps.filter((_, j) => j !== i) })
                    }
                  >
                    移除
                  </button>
                </div>
              ))}
              <button
                type="button"
                className="secondary"
                onClick={() =>
                  update({ steps: [...t.steps, { title: "", offset: 0 }] })
                }
              >
                <Icon name="plus" />
                添加任务
              </button>
            </section>
          )}
          <div className="pj-row">
            {folder && !edit && t.kind === "note" && !target && (
              <button
                type="button"
                className="secondary"
                onClick={() =>
                  update({ id: undefined, body: "", title: "未命名笔记" })
                }
              >
                改为空白笔记
              </button>
            )}
            <button className="primary" disabled={busy || (!!target && !note)}>
              {edit ? "保存模板" : note ? "确认套用" : "创建" + kinds[t.kind]}
            </button>
          </div>
        </form>
      )}
    </section>
  );
}
