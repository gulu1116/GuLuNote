import { useState, type ReactNode } from "react";
import { Link, useNavigate } from "react-router-dom";
import { Modal } from "../components/Primitives";
import { useLibrary } from "../data/context";
import { api, write } from "../data/session";
import { draftGet } from "../data/drafts";
import { ensureServerNote, loadServer } from "../data/server";
import { writeRecoverable } from "../data/requests";
import { rootOptions, tagOptions } from "../data/listing";
import { savePendingEditor } from "../data/pending-editor";
import { ask } from "../lib/confirm";
import { sectionNames, uid, type Section } from "../data/types";
import { folderPath } from "../lib/domain";
import {
  expected,
  flags,
  message,
  targetUrl,
  timeLabel,
  updated,
  type Source,
  type Capture,
  type Target,
} from "./client";
import type { Line } from "./InlineTodos";

type Kind = "capture" | "note";
type Props = { origin: Source; kind: Kind; line?: Line };
type Selection = Props & { lines: Line[]; another: boolean };
type Preview = {
  title: string;
  markdown: string;
  assets: Source["assets"];
  existing?: Target;
  preview_token: string;
};
const targetLabel = (target: Target) =>
  ({ task: "任务", note: "笔记", project: "项目" })[target.target_type];

async function guardNote(id: string, epoch: string) {
  await savePendingEditor(id);
  if (await draftGet(id, epoch))
    throw Error("请先在编辑器确认本机草稿，再选择待办");
}

export function Convert({
  origin,
  kind,
  line,
  renderTrigger,
}: Props & {
  renderTrigger?: (open: () => void, label: string) => ReactNode;
}) {
  const { notify, replace } = useLibrary();
  const [selection, select] = useState<Selection>();
  const [issue, setIssue] = useState("");
  const [broken, setBroken] = useState("");
  const [undoing, setUndoing] = useState(false);
  const targets = origin.targets.filter((t) =>
    line ? t.line_id === line.line_id : true,
  );
  const navigate = useNavigate();
  async function open() {
    setIssue("");
    try {
      if (kind === "note") await guardNote(origin.id, origin.library_epoch);
      const lines: Line[] = [];
      if (
        kind === "capture" &&
        !line &&
        flags().inline_todos_enabled &&
        origin.markdown.includes("[")
      ) {
        const current = await api(
          "/inline-todos?source_type=capture&source_id=" + origin.id,
        );
        if (current.items[0]?.origin.edit_token !== origin.edit_token)
          throw Error("原文已改变，请重新选择");
        lines.push(...current.items[0].items);
      }
      select({ origin, kind, line, lines, another: targets.length > 0 });
    } catch (e) {
      setIssue(message(e));
      updated();
    }
  }
  async function visit(target: Target) {
    try {
      const check = await api("/conversions/" + target.conversion_id);
      if (!check.available) {
        setBroken(target.conversion_id);
        return;
      }
      if (target.target_type === "note")
        replace(await ensureServerNote(target.target_id, true));
      navigate(targetUrl(target));
    } catch (e) {
      setIssue(message(e));
    }
  }
  async function undo(target: Target) {
    setUndoing(true);
    try {
      if (kind === "note") await guardNote(origin.id, origin.library_epoch);
      if (target.target_type === "note")
        await guardNote(target.target_id, origin.library_epoch);
      const path = "/conversions/" + target.conversion_id;
      const state = await api(path);
      const warning =
        target.target_type === "project"
          ? "仅解除关联，保留项目。"
          : state.can_recycle
            ? "目标未改动，将移入回收站。"
            : "目标已变更、有其他引用或不可用，将保留目标。";
      if (
        !(await ask({
          title: "撤销转化",
          message: warning,
          confirm: "撤销转化",
          cancel: "保留",
        }))
      )
        return;
      const result = await writeRecoverable(
        path + "/undo",
        expected(state),
        target.conversion_id,
      );
      notify(
        result.recycled
          ? "已撤销，目标已移入回收站"
          : "已解除转化关联，保留目标",
      );
      setIssue("");
      updated();
      replace(await loadServer());
    } catch (e) {
      setIssue(message(e));
    } finally {
      setUndoing(false);
    }
  }
  return (
    <>
      {targets.map((t) => (
        <span className="capture-target" key={t.conversion_id}>
          <button
            className="text-button"
            onClick={() => void visit(t)}
            title={new Date(t.created_at).toLocaleString()}
          >
            已转{targetLabel(t)} · 打开
          </button>
          {broken === t.conversion_id && (
            <>
              <Link to="/trash">前往回收站恢复</Link>
              <small>撤销关联可重新纳入</small>
            </>
          )}
          <button
            className="text-button"
            disabled={undoing}
            onClick={() => void undo(t)}
          >
            {broken === t.conversion_id ? "解除失效关联" : "撤销转化"}
          </button>
        </span>
      ))}
      {renderTrigger ? (
        renderTrigger(
          open,
          targets.length
            ? "再转一份…"
            : flags().projects_enabled
              ? "转为任务、笔记或项目…"
              : "转为任务或笔记…",
        )
      ) : (
        <button className="text-button" onClick={() => void open()}>
          {targets.length ? "再转一份" : line ? "转为任务" : "转为"}
        </button>
      )}
      {issue && <small role="alert">{issue}</small>}
      {selection && (
        <ConversionDialog
          selection={selection}
          close={() => select(undefined)}
        />
      )}
    </>
  );
}

function ConversionDialog({
  selection,
  close,
}: {
  selection: Selection;
  close: () => void;
}) {
  const { kind, origin, lines, another } = selection;
  const { data, notify, replace } = useLibrary();
  const capture = kind === "capture" ? (origin as Capture) : null;
  const [line, choose] = useState(selection.line);
  const suggestion = (item?: Line) =>
    item?.excerpt ??
    (origin.markdown
      .split(/\r?\n/)
      .find((s) => s.trim())
      ?.trim() ||
      (capture
        ? "图片记录 · " + capture.day_key + " " + timeLabel(capture)
        : ""));
  const [title, setTitle] = useState(() => suggestion(line));
  const [type, target] = useState<Target["target_type"]>("task");
  const [section, setSection] = useState<Section>("inbox");
  const [folder, setFolder] = useState("");
  const [noteType, setType] = useState("");
  const [tags, setTags] = useState<string[]>([]);
  const [check, setCheck] = useState(true);
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [plan, setPlan] = useState("");
  const [keep, setKeep] = useState(true);
  const [issue, setIssue] = useState("");
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<{
    view: Preview;
    command: Record<string, unknown>;
  }>();
  const [uncertain, pending] = useState(false);
  const source =
    kind === "note" ? origin.id : capture?.source || capture?.note_id;
  const selected = source && data?.notes.find((n) => n.id === source);
  const folders = data?.folders || [];
  async function review() {
    setBusy(true);
    setIssue("");
    try {
      if (kind === "note") await guardNote(origin.id, origin.library_epoch);
      const fields =
        type === "project"
          ? { title: title.trim() }
          : type === "task"
            ? {
                title: title.trim(),
                note_ids: source && keep ? [source] : [],
                plan_kind: plan ? "day" : "none",
                plan_start: plan || null,
                start_at: start || null,
                end_at: end || null,
              }
            : {
                title: title.trim(),
                folder_id:
                  folder || rootOptions().find((s) => s.code === section)?.id,
                note_type: noteType || null,
                tag_ids: tags,
              };
      const input = {
        ...expected(origin),
        source_id: origin.id,
        source_type: kind,
        target_type: type,
        fields,
        asset_ids: origin.assets.map((a) => a.id),
        check_source: !!line && check,
        another,
        ...(line
          ? {
              block_id: line.block_id,
              line_id: line.line_id,
              line_hash: line.line_hash,
              checked_before: line.checked,
            }
          : {}),
      };
      const view = await write("/conversions/preview", input);
      setPreview({
        view,
        command: {
          ...input,
          operation_id: uid(),
          preview_token: view.preview_token,
        },
      });
    } catch (e) {
      setIssue("无法预览 · " + message(e));
    } finally {
      setBusy(false);
    }
  }
  async function submit() {
    if (!preview || busy) return;
    setBusy(true);
    setIssue("");
    try {
      if (kind === "note" && !uncertain)
        await guardNote(origin.id, origin.library_epoch);
      const result = await write("/conversions", preview.command);
      pending(false);
      notify("已转为" + targetLabel(result) + " · 可从原文打开");
      updated();
      close();
      void loadServer()
        .then(replace)
        .catch(() => notify("已保存，刷新后查看最新列表"));
    } catch (e) {
      const status = (e as { status?: number }).status;
      if (status && status < 500 && status !== 408) {
        pending(false);
        setIssue("请重新核对原文和目标 · " + message(e));
      } else {
        pending(true);
        setIssue("结果尚未确认，请沿用原操作重试");
      }
    } finally {
      setBusy(false);
    }
  }
  return (
    <Modal
      title={
        another
          ? "再转一份"
          : kind === "capture" && flags().projects_enabled
            ? "转化速记"
            : "转为笔记或任务"
      }
      onClose={async () => {
        if (
          !busy &&
          (!uncertain ||
            (await ask({
              title: "转化结果尚未确认",
              message: "关闭后请在原记录查看转化结果。",
              confirm: "关闭",
            })))
        )
          close();
      }}
    >
      <div className="capture-convert">
        <fieldset disabled={!!preview || busy}>
          <label>
            目标
            <select
              value={type}
              onChange={(e) => target(e.target.value as Target["target_type"])}
            >
              <option value="task">任务</option>
              <option value="note">笔记</option>
              {kind === "capture" && !line && flags().projects_enabled && (
                <option value="project">项目</option>
              )}
            </select>
          </label>
          {type !== "project" && !!lines.length && (
            <label>
              转化范围
              <select
                value={line?.line_id || ""}
                onChange={(e) => {
                  const value = lines.find(
                    (item) => item.line_id === e.target.value,
                  );
                  choose(value);
                  setTitle(suggestion(value));
                }}
              >
                <option value="">整条速记</option>
                {lines.map((item) => (
                  <option key={item.line_id} value={item.line_id}>
                    第 {item.position + 1} 行 · {item.excerpt}
                  </option>
                ))}
              </select>
            </label>
          )}
          <label>
            标题
            <input value={title} onChange={(e) => setTitle(e.target.value)} />
          </label>
          {title.length > 512 && (
            <small>标题最多 512 字，请缩短标题，全文仍保留</small>
          )}
          {type === "project" ? (
            <p>速记全文将成为项目说明。</p>
          ) : type === "task" ? (
            <>
              <label>
                安排日
                <input
                  type="date"
                  value={plan}
                  disabled={!!start}
                  onChange={(e) => setPlan(e.target.value)}
                />
              </label>
              <label>
                计划开始
                <input
                  type="date"
                  value={start}
                  disabled={!!plan}
                  onChange={(e) => setStart(e.target.value)}
                />
              </label>
              <label>
                截止日期
                <input
                  type="date"
                  value={end}
                  onChange={(e) => setEnd(e.target.value)}
                />
              </label>
              <small>
                {!start && !end && !plan ? "未安排 · " : ""}本次不提醒
              </small>
              {source && (
                <label>
                  <input
                    type="checkbox"
                    checked={keep}
                    onChange={(e) => setKeep(e.target.checked)}
                  />
                  关联来源 · {(selected && selected.title) || "原笔记"}
                </label>
              )}
            </>
          ) : (
            <>
              <label>
                分区
                <select
                  value={section}
                  onChange={(e) => {
                    setSection(e.target.value as Section);
                    setFolder("");
                  }}
                >
                  {rootOptions().map((s) => (
                    <option key={s.id} value={s.code}>
                      {sectionNames[s.code]}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                目录
                <select
                  value={folder}
                  onChange={(e) => setFolder(e.target.value)}
                >
                  <option value="">分区根目录</option>
                  {folders
                    .filter((f) => f.section === section)
                    .map((f) => (
                      <option key={f.id} value={f.id}>
                        {folderPath(folders, f.id, section)}
                      </option>
                    ))}
                </select>
              </label>
              <label>
                笔记类型
                <select
                  value={noteType}
                  onChange={(e) => setType(e.target.value)}
                >
                  <option value="">无</option>
                  {["Log", "Ask", "Exp", "How", "Idea", "Ref"].map((t) => (
                    <option key={t}>{t}</option>
                  ))}
                </select>
              </label>
              {tagOptions().map((t) => (
                <label key={t.id}>
                  <input
                    type="checkbox"
                    checked={tags.includes(t.id)}
                    onChange={(e) =>
                      setTags(
                        e.target.checked
                          ? [...tags, t.id]
                          : tags.filter((id) => id !== t.id),
                      )
                    }
                  />
                  {t.name}
                </label>
              ))}
            </>
          )}
          {line && (
            <label>
              <input
                type="checkbox"
                checked={check}
                onChange={(e) => setCheck(e.target.checked)}
              />
              同步勾选原复选框 · 第 {line.position + 1} 行
            </label>
          )}
        </fieldset>
        <strong>
          {line
            ? preview
              ? "已核对选中行"
              : "选中行"
            : preview
              ? "已核对全文"
              : "原文"}
        </strong>
        <div className="capture-text">
          {preview?.view.markdown ?? line?.excerpt ?? origin.markdown}
        </div>
        {(preview?.view.assets ?? (line ? [] : origin.assets)).map((file) => (
          <p key={file.id}>{file.name} · 引用原附件</p>
        ))}
        <p>保留原文并添加目标链接</p>
        {issue && <p role="alert">{issue}</p>}
        <div className="capture-bar">
          {preview ? (
            <>
              <button
                disabled={busy || uncertain}
                onClick={() => {
                  setPreview(undefined);
                  setIssue("");
                }}
              >
                返回修改
              </button>
              {preview.view.existing ? (
                <Link to={targetUrl(preview.view.existing)}>打开已有目标</Link>
              ) : (
                <button
                  className="primary"
                  disabled={busy}
                  onClick={() => void submit()}
                >
                  {uncertain ? "同号重试" : "确认转化"}
                </button>
              )}
            </>
          ) : (
            <button
              className="primary"
              disabled={busy || !title.trim() || title.length > 512}
              onClick={() => void review()}
            >
              预览转化
            </button>
          )}
        </div>
      </div>
    </Modal>
  );
}
