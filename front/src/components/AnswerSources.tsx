import { useState } from "react";
import type { Answer, Evidence } from "../data/types";
import { globalCoverage, materialNames } from "../lib/question-materials";
import { Icon } from "./Primitives";

type Props = {
  answer: Answer;
  global?: boolean;
  onSelect: (source: Evidence) => void;
};

function SourceList({ answer, global, onSelect }: Props) {
  const { evidence, context, agentSteps } = answer;
  const [query, setQuery] = useState("");
  const [kind, setKind] = useState("");
  const kinds = [...new Set(evidence.map((e) => e.sourceKind || "note"))];
  const keyword = query.trim().toLowerCase();
  const matches = evidence.filter(
    (source) =>
      (!kind || (source.sourceKind || "note") === kind) &&
      (!keyword ||
        [source.title, source.path].some((s) =>
          s?.toLowerCase().includes(keyword),
        )),
  );
  return (
    <div className="source-panel">
      {context && (
        <div className="inline-note">
          {global &&
            globalCoverage(context).map((line) => <p key={line}>{line}</p>)}
          {!global && !!context.projects_read && (
            <p>
              本次读取 {context.projects_read}{" "}
              个项目的基本信息，未展开关联资料。
            </p>
          )}
          {!global && !!context.tasks_available && (
            <p>
              本次提供待办 {context.tasks_read} / {context.tasks_available} 项。
              {context.tasks_read < context.tasks_available &&
                "其余待办未包含在本次回答中。"}
            </p>
          )}
          {context.pdf?.map((d) => (
            <p key={d.asset_id}>
              {d.name}，本机处理 {d.processed_pages} / {d.total_pages}{" "}
              页，本次仅提供第 {d.selected_pages.join("、")} 页片段
              {d.partial ? "，部分文件内容尚未识别" : ""}。
            </p>
          ))}
        </div>
      )}
      {!!agentSteps && (
        <p className="inline-note">已完成 {agentSteps} 次资料查阅</p>
      )}
      {evidence.length > 5 && (
        <div className="source-filters">
          <input
            type="search"
            className="form-input"
            aria-label="搜索来源"
            placeholder="搜索标题或路径"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          {kinds.length > 1 && (
            <select
              className="form-input"
              aria-label="来源类型"
              value={kind}
              onChange={(e) => setKind(e.target.value)}
            >
              <option value="">全部类型</option>
              {kinds.map((k) => (
                <option key={k} value={k}>
                  {materialNames[k]}
                </option>
              ))}
            </select>
          )}
        </div>
      )}
      <div className="source-list">
        {evidence.length > 0 && !matches.length && (
          <p role="status">没有匹配的来源</p>
        )}
        {matches.map((e) => (
          <button
            className="citation"
            key={e.id}
            disabled={e.unavailable}
            onClick={() => onSelect(e)}
          >
            <span>{materialNames[e.sourceKind || "note"] || "资料"}</span>
            <strong>
              {e.unavailable ? "来源已变化或不可用" : e.title}
              {e.page ? " · 第 " + e.page + " 页" : ""}
            </strong>
            <Icon name="chevron-right" />
          </button>
        ))}
      </div>
    </div>
  );
}

export function AnswerSources(props: Props) {
  const [open, setOpen] = useState(false);
  const count = props.answer.evidence.length;
  if (!count && !props.answer.context) return null;
  return (
    <details
      className="answer-sources"
      onToggle={(e) => setOpen(e.currentTarget.open)}
    >
      <summary>
        <Icon name="layers" />
        {count ? `参考来源 · ${count}` : "检索范围"}
        <Icon name="chevron-right" />
      </summary>
      {open && <SourceList {...props} />}
    </details>
  );
}
