import { useEffect, useState } from "react";
import { api, write, getLibraryEpoch } from "../data/session";
import { writeRecoverable } from "../data/requests";
type WorkflowOutput = {
  answer: string;
  citations: string[];
  unsupported?: string;
  filters?: Record<string, unknown>;
  replacement?: string;
  cards?: {
    question: string;
    answer: string;
    quote: string;
    evidence_id: string;
  }[];
};
export type WorkflowJob = {
  apply_origin?: import("../lib/scope-preview").ApplyOrigin;
  id: string;
  state: string;
  phase?: string;
  error?: string;
  created_at: string;
  result_json: WorkflowOutput | null;
  selection?: {
    note_id: string;
    start: number;
    end: number;
    quote: string;
    source_revision: string;
  };
  target?: { note_id: string; revision: string };
  provider_snapshot?: { display_name: string; model: string };
};
export function useWorkflowJob(context: string) {
  const key = "gulunote.workflow." + getLibraryEpoch() + "." + context;
  const storedId = () => {
    try {
      return localStorage.getItem(key) || "";
    } catch {
      return "";
    }
  };
  const [job, setJob] = useState<WorkflowJob>(),
    [error, setError] = useState(""),
    [submitting, setSubmitting] = useState(false),
    [storageNotice, setStorageNotice] = useState("");
  const [id, setId] = useState(storedId);
  useEffect(() => {
    setId(storedId());
    setJob(undefined);
    setError("");
  }, [key]);
  useEffect(() => {
    if (!id) return;
    let active = true,
      timer: ReturnType<typeof setTimeout>;
    const load = async () => {
      try {
        const next = await api<WorkflowJob>("/ai/requests/" + id);
        if (!active) return;
        setJob(next);
        setError("");
        if (["queued", "generating"].includes(next.state))
          timer = setTimeout(load, 1200);
      } catch (e) {
        if (active) setError((e as Error).message);
      }
    };
    void load();
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [id]);
  const start = async (body: Record<string, unknown>) => {
    setSubmitting(true);
    setError("");
    try {
      const r = await writeRecoverable("/ai/questions", body, context);
      setJob(undefined);
      setId(r.request_id);
      try {
        localStorage.setItem(key, r.request_id);
        setStorageNotice("");
      } catch {
        setStorageNotice(
          "任务已提交，但浏览器不能保存恢复位置；请先在此页查看结果，再检查浏览器存储空间。",
        );
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSubmitting(false);
    }
  };
  const cancel = async () => {
    try {
      if (id) {
        await write("/ai/requests/" + id + "/cancel");
        setJob(await api("/ai/requests/" + id));
      }
    } catch (e) {
      setError((e as Error).message);
    }
  };
  return {
    job,
    error: error || storageNotice,
    submitting,
    start,
    cancel,
    busy: submitting || (!!job && ["queued", "generating"].includes(job.state)),
  };
}
