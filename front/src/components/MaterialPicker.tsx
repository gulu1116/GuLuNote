import { previewText } from "../lib/domain";
import { useEffect, useState } from "react";
import { api, recoveryScope } from "../data/session";
import {
  type Choice,
  type MaterialKind,
  materialNames,
} from "../lib/question-materials";
import { Modal, ErrorMessage } from "./Primitives";

type Material = Choice & { title: string; excerpt: string };
const key = (m: Choice) => m.kind + ":" + m.id;

function useMatches(query: string, delay = 0) {
  const [page, setPage] = useState<{ items: Material[]; projects: boolean }>();
  const [error, setError] = useState("");
  const access = recoveryScope();
  useEffect(() => {
    setPage(undefined);
    setError("");
    if (!query) return;
    const controller = new AbortController();
    const fresh = () =>
      !controller.signal.aborted && recoveryScope() === access;
    const timer = window.setTimeout(() => {
      api("/ai/materials?" + query, {
        signal: controller.signal,
        cache: "no-store",
      })
        .then((response) => {
          if (fresh()) setPage(response);
        })
        .catch((e) => {
          if (fresh()) setError(e.message);
        });
    }, delay);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [query, delay, access]);
  return { page, error };
}

function useNames(choices: Choice[], includeArchived: boolean) {
  const query = choices.length && choices.length <= 8
    ? new URLSearchParams([
        ["include_archived", String(includeArchived)],
        ...choices.map((c) => ["ids", c.id]),
      ]).toString()
    : "";
  const { page } = useMatches(query);
  return new Map(page?.items.map((row) => [key(row), row.title]));
}

export function SelectedMaterials({
  choices,
  includeArchived,
}: {
  choices: Choice[];
  includeArchived: boolean;
}) {
  const names = useNames(choices, includeArchived);
  return (
    <>
      {choices
        .map((c) => names.get(key(c)) || materialNames[c.kind])
        .join("、")}
    </>
  );
}

export function MaterialPicker({
  initial,
  includeArchived,
  onClose,
  onConfirm,
}: {
  initial: Choice[];
  includeArchived: boolean;
  onClose: () => void;
  onConfirm: (choices: Choice[]) => void;
}) {
  const [picked, setPicked] = useState(initial);
  const [term, setTerm] = useState("");
  const [kind, setKind] = useState<MaterialKind | "all">("all");
  const names = useNames(initial, includeArchived);
  const [added, setAdded] = useState<Record<string, string>>({});
  const { page, error } = useMatches(
    new URLSearchParams({
      kind,
      q: term.trim(),
      include_archived: String(includeArchived),
    }).toString(),
    term ? 180 : 0,
  );
  const remove = (c: Choice) =>
    setPicked(picked.filter((i) => key(i) !== key(c)));
  const checkedKeys = new Set(picked.map(key));
  const counts = { note: 0, task: 0, project: 0 };
  for (const c of picked) counts[c.kind]++;
  return (
    <Modal
      title="选择问答资料"
      onClose={onClose}
      footer={
        <>
          <button
            className="text-button"
            disabled={!picked.length}
            onClick={() => setPicked([])}
          >
            清空选择
          </button>
          <button
            className="primary"
            disabled={
              !picked.length ||
              picked.length > 8 ||
              counts.task > 4 ||
              counts.project > 4
            }
            onClick={() => onConfirm(picked)}
          >
            只用这 {picked.length} 份资料
          </button>
        </>
      }
    >
      <div className="material-filters">
        <input
          type="search"
          data-autofocus
          className="form-input"
          aria-label="搜索问答资料"
          placeholder="搜索标题、正文或说明"
          maxLength={120}
          value={term}
          onChange={(e) => setTerm(e.target.value)}
        />
        <select
          className="secondary"
          aria-label="资料类型"
          value={kind}
          onChange={(e) => setKind(e.target.value as typeof kind)}
        >
          <option value="all">全部</option>
          <option value="note">笔记</option>
          <option value="task">任务</option>
          <option value="project">项目</option>
        </select>
      </div>
      <p className="inline-note">
        本地检索，最多选 8 份，任务和项目各限 4
        份。不会自动读取关联资料。确认后会开始新对话。
      </p>
      {!!picked.length && (
        <div className="material-chips">
          {picked.map((c) => {
            const title =
              added[key(c)] ||
              names.get(key(c)) ||
              materialNames[c.kind] + " " + c.id.slice(0, 6);
            return (
              <button
                key={key(c)}
                aria-label={"移除" + title}
                title={title}
                onClick={() => remove(c)}
              >
                <span>{title}</span> ×
              </button>
            );
          })}
        </div>
      )}
      <ErrorMessage message={error} />
      <div className="material-list">
        {!page && !error && <p role="status">正在检索…</p>}
        {page && !page.items.length && (
          <p role="status">
            {kind === "project" && !page.projects
              ? "项目功能已停用。"
              : "没有匹配的资料，请试试其他关键词。"}
          </p>
        )}
        {page?.items.map((m) => {
          const description =
            m.kind === "note"
              ? previewText(m.excerpt).replace(/^#{1,6}\s+/gm, "")
              : m.excerpt;
          const checked = checkedKeys.has(key(m));
          return (
            <label key={key(m)}>
              <input
                type="checkbox"
                checked={checked}
                disabled={
                  !checked &&
                  (picked.length >= 8 ||
                    (m.kind !== "note" && counts[m.kind] >= 4))
                }
                onChange={() => {
                  if (checked) return remove(m);
                  setAdded({ ...added, [key(m)]: m.title });
                  setPicked([...picked, { kind: m.kind, id: m.id }]);
                }}
              />
              <span>
                <strong>{m.title || "无标题"}</strong>
                {!!description.trim() && <small>{description}</small>}
              </span>
              <small>{materialNames[m.kind]}</small>
            </label>
          );
        })}
      </div>
    </Modal>
  );
}
