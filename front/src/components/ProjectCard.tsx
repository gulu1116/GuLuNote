import { useState } from "react";
import { useLibrary } from "../data/context";
import { idSet } from "../lib/group-by";
import { notesInScope } from "../lib/domain";
import { TaskSourcesPicker } from "./TaskSourcesPicker";
import { writeRecoverable } from "../data/requests";
import { type KnowledgeCard } from "../lib/knowledge";
import { WorkflowRunner } from "./WorkflowRunner";
import { AnswerMarkdown } from "./MarkdownView";
import { ErrorMessage } from "./Primitives";
export function ProjectCard({
  scope,
  scopeRef,
  title,
  card,
  onSaved,
}: {
  scope: Record<string, unknown>;
  scopeRef: Record<string, string>;
  title: string;
  card?: KnowledgeCard;
  onSaved: () => void;
}) {
  const { data } = useLibrary();
  const [tasks, setTasks] = useState<string[]>([]);
  const notes = notesInScope(
    data!.notes,
    data!.folders,
    (scope.note_ids as string[] | undefined) ?? String(scope.folder_id),
    !!scope.include_archived,
  );
  const [error, setError] = useState(""),
    [saved, setSaved] = useState("");
  return (
    <section>
      <h3>{card ? "更新项目接续卡" : "创建项目接续卡"}</h3>
      <p>
        从实际选取的资料整理上次结论、未解决问题和下一步。每次最多提供8份来源，草稿确认后保存。再次打开先显示已保存内容。
      </p>
      <TaskSourcesPicker notes={idSet(notes)} selected={tasks} onChange={setTasks} />
      <WorkflowRunner
        context={"project." + (card?.id || JSON.stringify(scopeRef))}
        workflow="project"
        scope={{
          ...scope,
          include_tasks: tasks.length > 0,
          task_ids: tasks.length ? tasks : undefined,
        }}
        prompt="请生成项目接续卡：上次确认的结论、待确认问题、下一步和需要重读的资料。每项有来源，不猜测事实，区分事件日期和记录日期。待办状态由系统单独展示。"
        button="生成接续草稿"
      >
        {(job) => (
          <>
            <AnswerMarkdown body={job.result_json?.answer || ""} />
            <ErrorMessage message={error} />
            <button
              className="primary"
              disabled={saved === job.id}
              onClick={() =>
                void writeRecoverable(
                  "/ai/cards",
                  {
                    request_id: job.id,
                    kind: "project",
                    title,
                    card_id: card?.id,
                    expected_revision: card?.revision || "0",
                    scope_ref: scopeRef,
                  },
                  job.id,
                )
                  .then(() => {
                    setSaved(job.id);
                    onSaved();
                  })
                  .catch((e) => setError(e.message))
              }
            >
              {saved === job.id ? "已保存接续卡" : "确认保存接续卡"}
            </button>
          </>
        )}
      </WorkflowRunner>
    </section>
  );
}
