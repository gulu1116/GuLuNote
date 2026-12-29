import { useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { Icon, Modal, Empty } from "../components/Primitives";
import { api } from "../data/session";
import { useLibrary } from "../data/context";
import { type Controls, type Clip, scope } from "./model";
import { Star, Options, Attachment } from "./Common";

const media = [
  "网页",
  "书籍",
  "文章",
  "播客",
  "视频",
  "帖子",
  "其他音频",
  "文件",
  "其他",
];
const state = (r: Clip) =>
  r.archived
    ? "已归档"
    : r.status === "read"
      ? "已读"
      : r.status === "reading"
        ? "在读"
        : "待读";
export function Collect({ c, close }: { c: Controls; close: () => void }) {
  const [method, set] = useState("链接"),
    [error, fail] = useState(""),
    [duplicate, found] = useState<Clip>();
  const navigate = useNavigate();
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    const action = (e.nativeEvent as SubmitEvent).submitter?.getAttribute(
      "value",
    );
    try {
      if (action === "append" && duplicate) {
        if (!String(form.get("excerpt") || "").trim())
          throw Error("请先填写要追加的摘录");
        await c.save("clips/" + duplicate.id, {
          action: "append",
          expected_revision: String(duplicate.revision),
          excerpt: form.get("excerpt"),
        });
      } else {
        const payload = Object.fromEntries(form);
        const result = await c.save("clips", {
          ...payload,
          tags: String(payload.tags).split(/[,，\s]+/),
          published: payload.published || null,
          project_id: payload.project_id || null,
          area_id: payload.area_id || null,
          force: action === "force",
        });
        if (result.duplicate) {
          found(c.data.clips.find((x) => x.id === result.duplicate));
          return;
        }
      }
      close();
    } catch (e) {
      fail((e as Error).message);
    }
  }
  return (
    <Modal title="新建剪藏" onClose={close} confirmDiscard>
      <form
        className="resource-form"
        onSubmit={submit}
        onChange={() => found(undefined)}
      >
        <div className="resource-tools">
          {["链接", "摘录", "笔记", "文件"].map((k) => (
            <button
              key={k}
              className="secondary"
              type="button"
              aria-pressed={k === method}
              onClick={() => {
                set(k);
                found(undefined);
              }}
            >
              {k}
            </button>
          ))}
        </div>
        {method === "链接" ? (
          <label>
            原文地址
            <input
              autoFocus
              type="url"
              name="url"
              required
              placeholder="https://"
            />
          </label>
        ) : method === "文件" || method === "笔记" ? (
          <label>
            选择{method}
            <select
              required
              name={method === "文件" ? "asset_id" : "note_id"}
              defaultValue=""
            >
              <option value="">请选择</option>
              <Options
                items={method === "文件" ? c.data.files : c.data.notes}
              />
            </select>
          </label>
        ) : null}
        <label>
          标题
          <input name="title" placeholder="留空时从来源提取" maxLength={512} />
        </label>
        <label>
          载体
          <select
            name="media"
            key={method}
            defaultValue={method === "文件" ? "文件" : "网页"}
          >
            {media.map((m) => (
              <option key={m}>{m}</option>
            ))}
          </select>
        </label>
        <label>
          摘录
          <textarea name="excerpt" required={method === "摘录"} rows={3} />
        </label>
        <label>
          我的批注
          <textarea name="annotation" rows={2} />
        </label>
        <details>
          <summary>出处、标签与归属</summary>
          <label>
            作者
            <input name="author" />
          </label>
          <label>
            发布日期
            <input type="date" name="published" />
          </label>
          <label>
            标签
            <input name="tags" placeholder="用逗号或空格分隔" />
          </label>
          {c.data.enabled.projects && (
            <>
              <label>
                项目
                <select name="project_id">
                  <option value="">不关联</option>
                  <Options
                    items={c.data.projects.filter(
                      (x) => !["Done", "Cancelled"].includes(x.status!),
                    )}
                  />
                </select>
              </label>
              <label>
                领域
                <select name="area_id">
                  <option value="">不关联</option>
                  <Options
                    items={c.data.areas.filter((x) => x.status !== "Archived")}
                  />
                </select>
              </label>
            </>
          )}
        </details>
        {duplicate ? (
          <>
            <b>已经收录过「{duplicate.title}」</b>
            <div className="resource-tools">
              <button
                type="button"
                className="secondary"
                onClick={() => {
                  close();
                  navigate("/resources/clips/" + duplicate.id);
                }}
              >
                打开已有
              </button>
              <button className="secondary" value="append" disabled={c.busy}>
                仅追加摘录
              </button>
              <button className="secondary" value="force" disabled={c.busy}>
                仍然新建
              </button>
            </div>
          </>
        ) : (
          <button className="primary" disabled={c.busy}>
            保存剪藏
          </button>
        )}
        {error && <span role="alert">{error}</span>}
      </form>
    </Modal>
  );
}

function Reader({ r, c, close }: { r: Clip; c: Controls; close: () => void }) {
  const [detail, set] = useState<{ excerpt: string; annotation: string }>(),
    [error, fail] = useState("");
  const navigate = useNavigate();
  const { data } = useLibrary();
  useEffect(() => {
    let ok = true;
    api("/resources/clips/" + r.id)
      .then((d) => {
        if (ok) {
          if (d.revision !== String(r.revision)) fail("资料已变化，请刷新");
          else set(d);
        }
      })
      .catch((e) => fail(e.message));
    return () => {
      ok = false;
    };
  }, [r.id, r.revision]);
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const action = (e.nativeEvent as SubmitEvent).submitter?.getAttribute(
      "value",
    );
    const fields = Object.fromEntries(new FormData(e.currentTarget));
    try {
      const result = await c.save("clips/" + r.id, {
        expected_revision: String(r.revision),
        action,
        ...fields,
        folder_id: fields.folder_id || null,
      });
      if (result.note_id) navigate("/notes/" + result.note_id);
      else close();
    } catch (e) {
      fail((e as Error).message);
    }
  }
  return (
    <Modal title="阅读剪藏" onClose={close} confirmDiscard>
      <div className="resource-form clip-reader">
        <b>{r.title}</b>
        <small>
          {[r.media, r.author, r.published, state(r), ...r.tags]
            .filter(Boolean)
            .join(" · ")}
        </small>
        {r.url && (
          <a href={r.url} rel="noreferrer" target="_blank">
            {r.url} ↗
          </a>
        )}
        {r.note_id && <Link to={"/notes/" + r.note_id}>打开来源笔记</Link>}
        {r.asset_id && (
          <Attachment file={c.data.files.find((f) => f.id === r.asset_id)} />
        )}
        {detail && (detail.excerpt || detail.annotation) && (
          <div className="clip-body">
            {detail.excerpt && <p>{detail.excerpt}</p>}
            {detail.annotation && (
              <p className="clip-annotation">批注 · {detail.annotation}</p>
            )}
          </div>
        )}
        {!detail && !error && <span role="status">正在读取…</span>}
        {r.status !== "read" && (
          <details>
            <summary>阅读位置{r.progress && " · " + r.progress}</summary>
            <form className="resource-tools" onSubmit={submit}>
              <input
                required
                name="progress"
                aria-label="阅读位置"
                placeholder="百分比、页码或时间码"
                defaultValue={r.progress}
              />
              <button disabled={c.busy} value="progress" className="secondary">
                保存位置
              </button>
            </form>
          </details>
        )}
        <form className="resource-tools" onSubmit={submit}>
          <button
            className="secondary"
            value={r.archived ? "restore" : "archive"}
            disabled={c.busy}
          >
            {r.archived ? "取消归档" : "归档"}
          </button>
          <button
            className="primary"
            value={r.status === "read" ? "unread" : "read"}
            disabled={c.busy}
          >
            {r.status === "read" ? "退回待读" : "标为已读"}
          </button>
        </form>
        {error && <span role="alert">{error}</span>}
        {detail && (
          <details className="clip-edit">
            <summary>编辑与提炼</summary>
            <form className="resource-form" onSubmit={submit}>
              <label>
                标题
                <input name="title" defaultValue={r.title} required />
              </label>
              <label>
                摘录
                <textarea
                  rows={5}
                  name="excerpt"
                  defaultValue={detail.excerpt}
                />
              </label>
              <label>
                我的批注
                <textarea
                  rows={3}
                  name="annotation"
                  defaultValue={detail.annotation}
                />
              </label>
              <button className="secondary" value="edit" disabled={c.busy}>
                保存修改
              </button>
              <label>
                提炼到
                <select name="folder_id">
                  <option value="">待整理</option>
                  {data!.folders.map((f) => (
                    <option key={f.id} value={f.id}>
                      {f.name}
                    </option>
                  ))}
                </select>
              </label>
              <button className="primary" value="extract" disabled={c.busy}>
                提炼为笔记
              </button>
            </form>
          </details>
        )}
        {r.derived.map((id) => (
          <Link key={id} to={"/notes/" + id}>
            {c.data.notes.find((n) => n.id === id)?.title || "查看已提炼笔记"}
          </Link>
        ))}
      </div>
    </Modal>
  );
}

export function Clippings({ c, id }: { c: Controls; id?: string }) {
  const [filter, set] = useState("未读"),
    [old, sort] = useState(false),
    [q, search] = useState(""),
    [type, choose] = useState(""),
    [advanced, expand] = useState(false),
    [undo, remember] = useState<{ id: string; revision: string }>(),
    [project, pick] = useState(""),
    [area, selectArea] = useState("");
  const { clips } = c.data;
  const navigate = useNavigate();
  const rows = clips
    .filter(scope(c.data, "clip", project, area))
    .filter(
      (r) =>
        (!type || r.media === type) &&
        (filter === "全部" ||
          (filter === "未读"
            ? !r.archived && r.status !== "read"
            : state(r) === filter)) &&
        [r.title, r.url, r.author, ...r.tags]
          .join(" ")
          .toLowerCase()
          .includes(q.toLowerCase()),
    );
  if (old) rows.reverse();
  const unread = rows.filter((x) => x.status !== "read" && !x.archived);
  const active = clips.find((r) => r.id === id);
  const filters = [project, area, type, old].filter(Boolean).length;
  function reset() {
    choose("");
    pick("");
    selectArea("");
    sort(false);
  }
  const read = async (r: Clip, i: number) => {
    const next = rows[i + 1] || rows[i - 1];
    try {
      remember(
        await c.save("clips/" + r.id, {
          action: "read",
          expected_revision: String(r.revision),
        }),
      );
      requestAnimationFrame(() =>
        document
          .getElementById(next ? "open-" + next.id : "undo-read")
          ?.focus(),
      );
    } catch {}
  };
  return (
    <>
      {clips.length > 0 && (
        <>
          <div className="resource-controls">
            <select
              aria-label="阅读状态"
              title="未读包含待读和在读"
              value={filter}
              onChange={(e) => set(e.target.value)}
            >
              {["未读", "待读", "在读", "已读", "已归档", "全部"].map((x) => (
                <option key={x}>{x}</option>
              ))}
            </select>
            <small>{rows.length} 条</small>
            <input
              type="search"
              aria-label="搜索剪藏"
              placeholder="搜索剪藏"
              title="搜索标题、作者、标签或网址"
              value={q}
              onChange={(e) => search(e.target.value)}
            />
            <button
              className="text-button"
              aria-expanded={advanced}
              aria-controls="clip-filters"
              onClick={() => expand(!advanced)}
            >
              <Icon name="filter" />
              筛选{filters > 0 && " · " + filters}
            </button>
          </div>
          {advanced && (
            <div className="resource-filters" id="clip-filters">
              <select
                aria-label="载体"
                value={type}
                onChange={(e) => choose(e.target.value)}
              >
                <option value="">全部载体</option>
                {media
                  .filter((m) => clips.some((x) => x.media === m))
                  .map((m) => (
                    <option key={m}>{m}</option>
                  ))}
              </select>
              {c.data.projects.length > 0 && (
                <select
                  aria-label="所属项目"
                  value={project}
                  onChange={(e) => pick(e.target.value)}
                >
                  <option value="">所有项目</option>
                  <Options items={c.data.projects} />
                </select>
              )}
              {c.data.areas.length > 0 && (
                <select
                  aria-label="所属领域"
                  value={area}
                  onChange={(e) => selectArea(e.target.value)}
                >
                  <option value="">所有领域</option>
                  <Options items={c.data.areas} />
                </select>
              )}
              <select
                aria-label="排序"
                value={old ? "old" : "new"}
                onChange={(e) => sort(e.target.value === "old")}
              >
                <option value="new">最新优先</option>
                <option value="old">最早优先</option>
              </select>
              <button
                className="text-button"
                disabled={!unread.length}
                onClick={() =>
                  navigate(
                    "/resources/clips/" +
                      unread[Math.floor(Math.random() * unread.length)].id,
                  )
                }
              >
                随机阅读
              </button>
              {filters > 0 && (
                <button className="text-button" onClick={reset}>
                  重置筛选
                </button>
              )}
            </div>
          )}
        </>
      )}
      {undo && (
        <div role="status">
          已标为已读{" "}
          <button
            id="undo-read"
            className="text-button"
            disabled={c.busy}
            onClick={() =>
              void c
                .save("clips/" + undo.id, {
                  action: "undo",
                  expected_revision: undo.revision,
                })
                .then(() => remember(undefined))
                .catch(() => {})
            }
          >
            撤销
          </button>
        </div>
      )}
      {rows.map((r, i) => (
        <div key={r.id} className="resource-row clip-row">
          <Link
            id={"open-" + r.id}
            to={"/resources/clips/" + r.id}
            title={r.title}
          >
            <strong>{r.title}</strong>
            <small>
              {[
                state(r),
                r.progress,
                r.media,
                r.author,
                ...r.tags,
                new Date(r.created_at).toLocaleDateString("zh-CN"),
              ]
                .filter(Boolean)
                .join(" · ")}
            </small>
          </Link>
          <Star c={c} id={r.id} kind="clip" />
          {r.status !== "read" && (
            <button
              disabled={c.busy}
              className="text-button clip-read"
              title="标为已读"
              aria-label="标为已读"
              onClick={() => read(r, i)}
            >
              <Icon name="check" />
              <span>标为已读</span>
            </button>
          )}
        </div>
      ))}
      {!rows.length && (
        <Empty
          action={
            clips.length > 0 && (
              <button
                className="text-button"
                onClick={() => {
                  reset();
                  set("全部");
                  search("");
                }}
              >
                查看全部剪藏
              </button>
            )
          }
        >
          {clips.length
            ? "当前筛选下没有剪藏"
            : "保存想读的链接、摘录、笔记或附件，稍后回来继续读。"}
        </Empty>
      )}
      {active && (
        <Reader
          key={active.id}
          c={c}
          r={active}
          close={() => navigate("/resources/clips", { replace: true })}
        />
      )}
      {id && !active && <p role="alert">剪藏不可用</p>}
    </>
  );
}
