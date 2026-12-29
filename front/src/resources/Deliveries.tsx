import { useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { Modal, Empty } from "../components/Primitives";
import { api } from "../data/session";
import { type Snapshot, type Controls } from "./model";
import { Attachment, Options } from "./Common";

const formats: Record<string, string> = {
  fixed: "固定笔记快照",
  live: "跟随笔记最新版本",
  text: "文字",
  url: "网址",
  file: "附件",
};
export function Deliveries({ c, id }: { c: Controls; id?: string }) {
  const [creating, set] = useState(false),
    [kind, choose] = useState("fixed"),
    [error, fail] = useState(""),
    [detail, show] = useState<{ id: string; content: string }>();
  const { data: d } = c;
  const navigate = useNavigate();
  const r = d.outcomes.find((x) => x.id === id),
    n = d.notes.find((x) => x.id === r?.note_id);
  useEffect(() => {
    let ok = true;
    if (id)
      api("/resources/outcomes/" + id)
        .then((result) => {
          if (ok) show({ id, content: result.content });
        })
        .catch((e) => fail(e.message));
    return () => {
      ok = false;
    };
  }, [id]);
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const fields = Object.fromEntries(new FormData(e.currentTarget));
    const note = d.notes.find((n) => n.id === fields.note_id);
    if (!fields.project_id && !fields.task_id) return fail("请选择项目或任务");
    try {
      await c.save("outcomes", {
        ...fields,
        task_id: fields.task_id || null,
        project_id: fields.project_id || null,
        kind,
        note_revision: note ? String(note.revision) : undefined,
        is_primary: !!fields.is_primary,
      });
      set(false);
    } catch (e) {
      fail((e as Error).message);
    }
  }
  const content = detail?.id === id ? detail?.content : undefined;
  return (
    <>
      <div className="resource-tools">
        <button
          className="primary"
          onClick={() => {
            fail("");
            set(true);
          }}
        >
          ＋ 提交成果
        </button>
        <Link to="/knowledge?tab=project">项目接续卡 ↗</Link>
        <Link to="/knowledge?tab=study">学习回顾 ↗</Link>
      </div>
      {d.outcomes.map((x) => (
        <div className="resource-row" key={x.id}>
          <div>
            <Link to={"/resources/outcomes/" + x.id}>
              {x.is_primary ? "★ " : ""}
              {x.title}
            </Link>
            <small>
              {[x.delivered, formats[x.kind], x.version_note]
                .filter(Boolean)
                .join(" · ")}
            </small>
          </div>
        </div>
      ))}
      {!d.outcomes.length && (
        <Empty>将任务或项目的产出保存为独立交付版本，之后仍能对照原文。</Empty>
      )}
      {creating && (
        <Modal title="提交成果" onClose={() => set(false)} confirmDiscard>
          <form className="resource-form" onSubmit={submit}>
            <label>
              名称
              <input required name="title" />
            </label>
            <label>
              项目
              <select name="project_id">
                <option value="">选择项目</option>
                <Options
                  items={d.projects.filter(
                    (p) => !["Done", "Cancelled"].includes(p.status!),
                  )}
                />
              </select>
            </label>
            <label>
              任务
              <select name="task_id">
                <option value="">选择任务</option>
                <Options items={d.tasks} />
              </select>
            </label>
            <label>
              交付方式
              <select value={kind} onChange={(e) => choose(e.target.value)}>
                {Object.entries(formats).map(([k, v]) => (
                  <option key={k} value={k}>
                    {v}
                  </option>
                ))}
              </select>
            </label>
            {kind === "text" ? (
              <textarea
                aria-label="交付内容"
                name="content"
                required
                rows={5}
              />
            ) : kind === "url" ? (
              <input
                aria-label="网址"
                required
                type="url"
                name="content"
                placeholder="https://"
              />
            ) : (
              <select
                key={kind}
                aria-label="交付来源"
                required
                name={kind === "file" ? "asset_id" : "note_id"}
                defaultValue=""
              >
                <option value="">选择来源</option>
                <Options items={kind === "file" ? d.files : d.notes} />
              </select>
            )}
            <label>
              交付日期
              <input
                type="date"
                required
                name="delivered"
                defaultValue={new Date().toLocaleDateString("sv-SE")}
              />
            </label>
            <label>
              版本说明
              <input name="version_note" />
            </label>
            <label className="checkline">
              <input type="checkbox" name="is_primary" />
              设为主交付
            </label>
            {error && <span role="alert">{error}</span>}
            <button className="primary" disabled={c.busy}>
              提交成果
            </button>
          </form>
        </Modal>
      )}
      {r && (
        <Modal
          title="查看成果"
          onClose={() => navigate("/resources/outcomes", { replace: true })}
        >
          <div className="resource-form">
            <b>{r.title}</b>
            <small>
              {r.delivered} · {formats[r.kind]} {r.version_note}
            </small>
            {r.note_id &&
              (n ? (
                <Link to={"/notes/" + n.id}>
                  查看最新笔记 · {n.title}
                  {n.revision !== r.note_revision
                    ? "（来源已变化，请复核）"
                    : ""}
                </Link>
              ) : (
                <span>原笔记已不可用</span>
              ))}
            {r.task_id && (
              <Link to={"/planner?task=" + r.task_id}>查看任务 ↗</Link>
            )}
            {r.project_id && (
              <Link to={"/projects/" + r.project_id}>查看项目 ↗</Link>
            )}
            {content &&
              (r.kind === "url" ? (
                <a href={content} rel="noreferrer" target="_blank">
                  {content}
                </a>
              ) : (
                <div style={{ whiteSpace: "pre-wrap" }}>{content}</div>
              ))}
            {r.asset_ids.map((a) => (
              <Attachment key={a} file={d.files.find((f) => f.id === a)} />
            ))}
          </div>
        </Modal>
      )}
    </>
  );
}

export function Files({ data }: { data: Snapshot }) {
  const [q, set] = useState(""),
    [unused, filter] = useState(false);
  const files = data.files.filter(
    (f) => f.title.includes(q) && (!unused || !f.references.length),
  );
  const reasons: Record<string, string> = {
    draft: "草稿",
    delivery: "固定成果",
    clip: "剪藏",
    current: "正文",
    explicit: "附件",
    version: "历史",
    conversion: "转化记录",
    export: "导出中",
    pending_insert: "待插入",
  };
  return (
    <>
      <div className="resource-tools">
        <input
          type="search"
          aria-label="筛选文件"
          placeholder="搜索附件名称"
          value={q}
          onChange={(e) => set(e.target.value)}
        />
        <button
          className="secondary"
          aria-pressed={unused}
          onClick={() => filter(!unused)}
        >
          仅无引用
        </button>
        <span>
          可访问的笔记附件 · {files.length} 个 ·{" "}
          {(files.reduce((s, x) => s + x.bytes, 0) / 1048576).toFixed(2)} MB
        </span>
      </div>
      {files.map((f) => (
        <div key={f.id} className="resource-row">
          <div>
            <Attachment file={f} />
            <small>
              {f.mime} · {Math.ceil(f.bytes / 1024)} KB ·{" "}
              {f.references.map((x) => reasons[x] || "其他依赖").join("、") ||
                "待复查"}
            </small>
            <details>
              <summary>校验与引用</summary>SHA-256 · {f.sha256}
              <p>
                <Link to={"/notes/" + f.owner_note_id}>查看所属笔记</Link>
              </p>
              {data.outcomes
                .filter((x) => x.asset_ids.includes(f.id))
                .map((x) => (
                  <p key={x.id}>
                    <Link to={"/resources/outcomes/" + x.id}>{x.title}</Link>
                  </p>
                ))}
            </details>
          </div>
        </div>
      ))}
    </>
  );
}
