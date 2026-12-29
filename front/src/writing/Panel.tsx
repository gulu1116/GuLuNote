import type { Frame } from "../lib/body-history";
import { codePointLength } from "../lib/unicode";
import { isEnter } from "../lib/keyboard";
import { useLatest } from "../hooks/latest";
import {
  memo,
  useEffect,
  useMemo,
  useRef,
  useState,
  type MutableRefObject,
} from "react";
import { Inspector } from "../components/Inspector";
import { ask, discard } from "../lib/confirm";
import { ErrorMessage } from "../components/Primitives";
import { api, libraryScope } from "../data/session";
import { ensureServerNote } from "../data/server";
import { writeRecoverable } from "../data/requests";
import { savePendingEditor } from "../data/pending-editor";
import { useLibrary } from "../data/context";
import { copyText } from "../lib/clipboard";
import { expected } from "../captures/client";
import { advance, type Sprint, wordCount } from "./count";
import "./writing.css";

type Draft = {
  id: string;
  title: string;
  body: string;
  offset: number | null;
  original: string | null;
  revision: string;
  created_at: string;
};
type State = {
  drafts: Draft[];
  goal: null | {
    id: string;
    target: number;
    deadline?: string;
    achieved?: string;
  };
};

const DraftStats = memo(function DraftStats({ draft }: { draft: Draft }) {
  return (
    <small>
      {new Date(draft.created_at).toLocaleString("zh-CN")} ·{" "}
      {wordCount(draft.body)} 字
    </small>
  );
});

export function useSprint(id: string, enabled: boolean, body: string) {
  const key = "gulunote.sprint." + libraryScope() + "." + id;
  const [sprint, set] = useState<Sprint | undefined>(() => {
    try {
      const value = JSON.parse(localStorage.getItem(key) || "null");
      return value?.target > 0 ? value : undefined;
    } catch {
      return;
    }
  });
  const active = useRef(sprint);
  const latestBody = useLatest(body);
  useEffect(() => {
    if (!enabled || sprint?.status !== "写作中") return;
    const timer = setTimeout(
      () => {
        const current = active.current;
        if (current?.status === "写作中")
          update(
            advance(
              current,
              latestBody.current,
              latestBody.current,
              Date.now(),
            ),
          );
      },
      Math.max(0, sprint.end - Date.now()),
    );
    return () => clearTimeout(timer);
  }, [enabled, sprint?.end, sprint?.status]);
  function update(next: Sprint) {
    active.current = next;
    set(next);
    try {
      localStorage.setItem(key, JSON.stringify(next));
    } catch {
      /* 存储不足不影响正文输入 */
    }
  }
  function edit(previous: string, next: string) {
    const s = active.current;
    if (enabled && s?.status === "写作中" && previous !== next)
      update(advance(s, previous, next, Date.now()));
  }
  return { sprint, update, edit };
}

export function WritingPanel({
  id,
  body,
  close,
  frame,
  drop,
  sprint,
}: {
  id: string;
  body: string;
  close: () => void;
  frame: () => Frame;
  drop: MutableRefObject<((draft: string, pos: number) => void) | null>;
  sprint: ReturnType<typeof useSprint>;
}) {
  const path = "/writing/" + id;
  const { notify, replace } = useLibrary();
  const [data, set] = useState<State>(),
    [error, fail] = useState(""),
    [text, type] = useState(""),
    [name, title] = useState(""),
    [editing, edit] = useState<Draft>(),
    [lines, collapse] = useState(2),
    [busy, lock] = useState(false);
  const [tab, choose] = useState(
    sprint.sprint?.status === "写作中" ? "字数" : "草稿",
  );
  const [now, tick] = useState(Date.now);
  const count = useMemo(() => wordCount(body), [body]);
  const sequence = useRef(0);
  const goal = data?.goal;
  const s = sprint.sprint;
  async function refresh() {
    const n = ++sequence.current;
    try {
      const result = await api(path);
      if (n === sequence.current) set(result);
    } catch (e) {
      fail((e as Error).message);
    }
  }
  useEffect(() => {
    void refresh();
    return () => {
      sequence.current++;
    };
  }, [id]);
  useEffect(() => {
    if (s?.status !== "写作中") return;
    const timer = setInterval(() => tick(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [s?.status]);
  const [undo, remember] = useState<{ revision: string; draft: Draft }>();
  async function commit(action: string, fields: object = {}, draft?: Draft) {
    if (busy) return;
    lock(true);
    fail("");
    const original = frame();
    try {
      await savePendingEditor(id);
      const note = await api("/notes/" + id);
      if (note.markdown !== original.body || frame().body !== original.body)
        throw Error("正文有新修改，请先保存再重试。");
      if (action === "undo" && note.revision !== undo?.revision)
        throw Error("正文已改变，请手动选择插入位置。");
      const result = await writeRecoverable(
        path,
        {
          ...expected(note),
          action: action === "undo" ? "insert" : action,
          draft_id: draft?.id,
          draft_revision: draft?.revision,
          ...fields,
        },
        id,
      );
      if (result.note_revision) {
        const next = await ensureServerNote(id, true);
        const latest = next.notes.find((x) => x.id === id);
        if (!latest || String(latest.revision) !== result.note_revision)
          throw Error("操作已提交，请刷新并核对当前正文。");
        if (action === "insert" || action === "replace")
          sprint.edit(original.body, latest.body);
        replace(next);
        remember(undefined);
        if (action === "cut") {
          const updated: State = await api(path);
          const entry = updated.drafts.find((x) => x.id === result.id);
          if (entry) remember({ revision: result.note_revision, draft: entry });
        }
      }
      if (
        action === "add" ||
        action === "edit" ||
        (draft?.id === editing?.id && draft)
      ) {
        edit(undefined);
        type("");
        title("");
      }
      await refresh();
      notify(
        (
          {
            cut: "已移入草稿",
            copy: "已复制到草稿",
            insert: "已插入正文",
            replace: "已替换原文",
            undo: "已还原到正文",
            goal: "已设置本篇目标",
          } as Record<string, string>
        )[action] || "草稿已更新",
      );
    } catch (e) {
      fail((e as Error).message);
    } finally {
      lock(false);
    }
  }
  const offset = (pos: number) => codePointLength(body.slice(0, pos));
  useEffect(() => {
    drop.current = (draftId, pos) => {
      const row = data?.drafts.find((x) => x.id === draftId);
      if (row) void commit("insert", { offset: offset(pos) }, row);
    };
    return () => {
      drop.current = null;
    };
  });
  function collect(action: "copy" | "cut") {
    const { from, to } = frame();
    if (from === to) return fail("请先在正文中选中一段文字。");
    void commit(action, { offset: offset(from), body: body.slice(from, to) });
  }
  const remaining = s ? Math.max(0, Math.ceil((s.end - now) / 1000)) : 0;
  return (
    <Inspector
      title="创作"
      onClose={async () => {
        if (
          !text.trim() ||
          (await discard("草稿尚未保存，关闭后会放弃当前输入。", "放弃输入"))
        )
          close();
      }}
    >
      <div className="writing-panel">
        <div className="segmented">
          {["草稿", "字数"].map((t) => (
            <button
              key={t}
              className={tab === t ? "selected" : ""}
              aria-pressed={tab === t}
              onClick={() => choose(t)}
            >
              {t}
              {t === "草稿" && data ? " · " + data.drafts.length : ""}
            </button>
          ))}
        </div>
        <ErrorMessage
          message={error}
          retry={() => {
            fail("");
            void refresh();
          }}
        />
        {tab === "草稿" ? (
          <>
            <form
              onSubmit={(e) => {
                e.preventDefault();
                if (text.trim())
                  void commit(
                    editing ? "edit" : "add",
                    { title: name, body: text },
                    editing,
                  );
              }}
            >
              {editing && (
                <input
                  className="form-input"
                  aria-label="草稿名称"
                  maxLength={128}
                  placeholder="草稿名称"
                  value={name}
                  onChange={(e) => title(e.target.value)}
                />
              )}
              <textarea
                className="form-input"
                aria-label="备选段落"
                value={text}
                placeholder="写下备选段落，Enter 保存"
                rows={3}
                onChange={(e) => type(e.target.value)}
                onKeyDown={(e) => {
                  if (isEnter(e) && !e.shiftKey) {
                    e.preventDefault();
                    e.currentTarget.form?.requestSubmit();
                  }
                }}
              />
              <div className="action-row">
                <button disabled={busy || !text.trim()} className="primary">
                  {editing ? "保存修改" : "保存草稿"}
                </button>
                {editing ? (
                  <button
                    type="button"
                    className="secondary"
                    onClick={() => {
                      edit(undefined);
                      title("");
                      type("");
                    }}
                  >
                    取消
                  </button>
                ) : (
                  <>
                    <button
                      type="button"
                      className="secondary"
                      disabled={busy}
                      onClick={() => collect("copy")}
                    >
                      复制选段
                    </button>
                    <button
                      type="button"
                      className="secondary"
                      disabled={busy}
                      onClick={() => collect("cut")}
                    >
                      移入草稿
                    </button>
                  </>
                )}
              </div>
            </form>
            {undo && (
              <button
                className="text-button"
                disabled={busy}
                onClick={() =>
                  commit("undo", { offset: undo.draft.offset }, undo.draft)
                }
              >
                撤销移入，恢复原文
              </button>
            )}
            <label className="action-row">
              每条显示
              <select
                aria-label="显示行数"
                value={lines}
                onChange={(e) => collapse(+e.target.value)}
              >
                {[1, 2, 3, 4, 5, 0].map((i) => (
                  <option key={i} value={i}>
                    {i ? i + " 行" : "全部"}
                  </option>
                ))}
              </select>
            </label>
            {data && !data.drafts.length && (
              <p>这里仅保存本篇的备选文字。断线恢复仍由编辑器自动处理。</p>
            )}
            {data?.drafts.map((x) => (
              <section
                key={x.id}
                draggable
                onDragStart={(e) =>
                  e.dataTransfer.setData("application/gulunote-writing", x.id)
                }
              >
                <DraftStats draft={x} />
                {x.title && <strong>{x.title}</strong>}
                <p style={{ WebkitLineClamp: lines || undefined }}>{x.body}</p>
                <div className="action-row">
                  <button
                    className="secondary"
                    disabled={busy}
                    title="在当前光标插入并移出草稿"
                    onClick={() =>
                      commit("insert", { offset: offset(frame().from) }, x)
                    }
                  >
                    插入并移出
                  </button>
                  <button
                    className="text-button"
                    onClick={() =>
                      copyText(x.body)
                        .then(() => notify("已复制"))
                        .catch((e) => fail(e.message))
                    }
                  >
                    复制
                  </button>
                  <button
                    className="text-button"
                    disabled={busy}
                    onClick={async () => {
                      if (
                        !text.trim() ||
                        (await discard(
                          "放弃当前输入并编辑这条草稿？",
                          "放弃输入",
                        ))
                      ) {
                        edit(x);
                        type(x.body);
                        title(x.title);
                      }
                    }}
                  >
                    编辑
                  </button>
                  {x.original && x.original !== x.body && (
                    <button
                      className="text-button"
                      disabled={busy}
                      onClick={async () => {
                        if (
                          await ask({
                            title: "替换原文",
                            message:
                              "原文：" + x.original + "\n替换为：" + x.body,
                            confirm: "替换原文",
                            danger: true,
                          })
                        )
                          void commit("replace", { offset: x.offset }, x);
                      }}
                    >
                      对比替换
                    </button>
                  )}
                  <button
                    className="text-button"
                    disabled={busy}
                    onClick={async () => {
                      if (
                        await ask({
                          title: "删除草稿",
                          message:
                            "「" +
                            (x.title || "未命名草稿") +
                            "」删除后无法恢复。",
                          confirm: "删除草稿",
                          danger: true,
                        })
                      )
                        void commit("delete", {}, x);
                    }}
                  >
                    删除
                  </button>
                </div>
              </section>
            ))}
          </>
        ) : (
          <>
            <section>
              <small>本篇正文</small>
              <strong>
                {count.toLocaleString("zh-CN")} 字
                {goal && " / " + goal.target.toLocaleString("zh-CN") + " 字"}
              </strong>
              {goal && (
                <>
                  <progress max={goal.target} value={count} />
                  <p>
                    {Math.round((100 * count) / goal.target)}% ·{" "}
                    {count >= goal.target
                      ? "已达标"
                      : "还差 " + (goal.target - count) + " 字"}
                  </p>
                  {goal.deadline && <small>截稿日 {goal.deadline}</small>}
                  {goal.achieved && <small>首次达标 {goal.achieved}</small>}
                </>
              )}
              <form
                key={goal?.id}
                onSubmit={(e) => {
                  e.preventDefault();
                  const f = new FormData(e.currentTarget);
                  void commit("goal", {
                    target: Number(f.get("target")),
                    deadline: f.get("deadline") || null,
                    goal_id: goal?.id,
                  });
                }}
              >
                <label>
                  正文目标
                  <input
                    required
                    type="number"
                    min={1}
                    max={100000000}
                    className="form-input"
                    name="target"
                    defaultValue={goal?.target || 2000}
                  />
                </label>
                <label>
                  截稿日（选填）
                  <input
                    type="date"
                    className="form-input"
                    name="deadline"
                    defaultValue={goal?.deadline || ""}
                  />
                </label>
                <button className="secondary" disabled={busy || !data}>
                  设置本篇目标
                </button>
              </form>
            </section>
            <section>
              <strong>限时冲刺</strong>
              {s && (
                <>
                  <p>
                    {s.status} · 新增 {s.added} / {s.target} 字
                  </p>
                  <progress max={s.target} value={s.added} />
                </>
              )}
              {s?.status === "写作中" ? (
                <>
                  <strong>
                    剩余 {Math.floor(remaining / 60)}:
                    {String(remaining % 60).padStart(2, "0")}
                  </strong>
                  <button
                    className="secondary"
                    onClick={() =>
                      sprint.update({ ...s, status: "已放弃", final: count })
                    }
                  >
                    放弃冲刺，保留正文
                  </button>
                </>
              ) : (
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    const f = new FormData(e.currentTarget);
                    const start = Date.now();
                    tick(start);
                    sprint.update({
                      start,
                      end: start + Number(f.get("minutes")) * 60000,
                      baseline: count,
                      target: Number(f.get("target")),
                      added: 0,
                      status: "写作中",
                    });
                  }}
                >
                  <div className="writing-pair">
                    <label>
                      新增字数
                      <input
                        name="target"
                        required
                        type="number"
                        className="form-input"
                        min={1}
                        defaultValue={500}
                      />
                    </label>
                    <label>
                      分钟
                      <input
                        name="minutes"
                        required
                        type="number"
                        className="form-input"
                        min={1}
                        max={1440}
                        defaultValue={30}
                        list="writing-times"
                      />
                    </label>
                  </div>
                  <datalist id="writing-times">
                    {[30, 60, 120].map((n) => (
                      <option key={n}>{n}</option>
                    ))}
                  </datalist>
                  <button className="primary">开始冲刺</button>
                </form>
              )}
              <small>
                只计算本机在本篇新增的文字，删除不倒扣。关闭面板不停止计时。
              </small>
            </section>
          </>
        )}
      </div>
    </Inspector>
  );
}
