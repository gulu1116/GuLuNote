import { useState } from "react";
import { useLibrary } from "../data/context";
import { type Task, today } from "../data/types";
import { normalizePlanDate, displayPlanLabel } from "../lib/domain";
import { Modal, ErrorMessage } from "./Primitives";
export function TaskDialog({
  task,
  onClose,
}: {
  task: Task;
  onClose: () => void;
}) {
  const { data, run } = useLibrary();
  const [draft, setDraft] = useState(task),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [deleting, setDeleting] = useState(false);
  const current = data!.tasks.find((t) => t.id === task.id);
  const stale =
    !!draft.revision && (!current || current.revision !== draft.revision);
  return (
    <Modal
      side
      confirmDiscard
      title="任务详情"
      onClose={onClose}
      footer={
        <>
          <button
            className="text-button danger"
            disabled={
              !data!.tasks.some((t) => t.id === task.id) || busy || stale
            }
            onClick={() => setDeleting(true)}
          >
            删除事项
          </button>
          <button
            className="primary"
            disabled={
              busy ||
              stale ||
              deleting ||
              !draft.title.trim() ||
              (draft.period !== "none" &&
                !normalizePlanDate(draft.period, draft.date))
            }
            onClick={async () => {
              setBusy(true);
              try {
                await run({
                  type: "task.save",
                  task: {
                    ...draft,
                    title: draft.title.trim(),
                    date: normalizePlanDate(draft.period, draft.date),
                  },
                });
                onClose();
              } catch (e) {
                setError((e as Error).message);
              } finally {
                setBusy(false);
              }
            }}
          >
            保存事项
          </button>
        </>
      }
    >
      <ErrorMessage message={error} />
      {stale && (
        <p role="alert">
          {current
            ? "此事项已在其他窗口更新。请重新读取后再修改，当前草稿尚未保存。"
            : "此事项已删除，不能保存旧草稿。"}
          {current && (
            <button
              className="text-button"
              onClick={() => {
                setDraft(current);
                setError("");
                setDeleting(false);
              }}
            >
              重新读取事项
            </button>
          )}
        </p>
      )}
      {deleting ? (
        <>
          <p>删除“{task.title}”？关联的笔记会保留。</p>
          <button className="secondary" onClick={() => setDeleting(false)}>
            取消
          </button>{" "}
          <button
            className="danger-button"
            disabled={busy || stale}
            onClick={async () => {
              if (busy) return;
              setBusy(true);
              try {
                await run({
                  type: "task.delete",
                  id: task.id,
                  expectedRevision: draft.revision,
                });
                onClose();
              } catch (e) {
                setError((e as Error).message);
              } finally {
                setBusy(false);
              }
            }}
          >
            确认删除
          </button>
        </>
      ) : (
        <>
          <label>
            标题
            <input
              className="form-input"
              maxLength={512}
              value={draft.title}
              placeholder="想做的一件小事"
              onChange={(e) => setDraft({ ...draft, title: e.target.value })}
            />
          </label>
          <label>
            说明
            <textarea
              className="form-input"
              value={draft.description}
              placeholder="补充一点信息（可选）"
              onChange={(e) =>
                setDraft({ ...draft, description: e.target.value })
              }
            />
          </label>
          <div className="field-pair">
            <label>
              计划
              <select
                className="form-input"
                aria-label="计划"
                value={draft.period}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    period: e.target.value as Task["period"],
                    date: normalizePlanDate(
                      e.target.value,
                      draft.date || today(data!.preferences.timezone),
                    ),
                  })
                }
              >
                {[
                  ["none", "尚未安排"],
                  ["day", "某一天"],
                  ["week", "某一周的目标"],
                  ["month", "某个月的目标"],
                  ["year", "某一年的目标"],
                ].map(([k, t]) => (
                  <option value={k} key={k}>
                    {t}
                  </option>
                ))}
              </select>
            </label>
            <label>
              截止日期
              <input
                className="form-input"
                min="0001-01-01"
                max="9998-12-31"
                type="date"
                value={draft.due}
                onChange={(e) => setDraft({ ...draft, due: e.target.value })}
              />
            </label>
          </div>
          {draft.period !== "none" && (
            <label>
              {draft.period === "day" ? "安排日期" : "选择目标所属的时间"}
              <input
                className="form-input"
                min="0001-01-01"
                max="9998-12-31"
                type="date"
                value={draft.date}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    date: normalizePlanDate(draft.period, e.target.value),
                  })
                }
              />
            </label>
          )}
          <label>
            关联笔记（可选）
            <select
              className="form-input"
              aria-label="关联笔记"
              value={draft.noteId}
              onChange={(e) => setDraft({ ...draft, noteId: e.target.value })}
            >
              <option value="">不关联</option>
              {draft.noteId &&
                !data!.notes.some((n) => n.id === draft.noteId) && (
                  <option value={draft.noteId}>
                    关联笔记已删除（可重新选择）
                  </option>
                )}
              {data!.notes.map((n) => (
                <option key={n.id} value={n.id}>
                  {n.title}
                </option>
              ))}
            </select>
          </label>
          <p className="inline-note">
            安排：{displayPlanLabel(draft.period, draft.date)}
            。截止日期表示最晚完成时间，改期不会自动修改截止日期。
          </p>
        </>
      )}
    </Modal>
  );
}
