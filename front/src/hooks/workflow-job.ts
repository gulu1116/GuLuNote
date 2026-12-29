import { useEffect, useState } from "react";
import { api, write, getLibraryEpoch } from "../data/session";
import { writeRecoverable } from "../data/requests";
import { pollStatus } from "../lib/observe";
import { aiRunning, type AIRequest } from "../lib/providers";

type WorkflowOutput = {
  answer: string;
  unsupported?: string;
  filters?: Record<string, unknown>;
  replacement?: string;
  cards?: {
    question: string;
    answer: string;
    quote: string;
  }[];
};
export type WorkflowJob = AIRequest & {
  result_json: WorkflowOutput | null;
  selection?: { quote: string; source_revision: string };
  target?: { revision: string };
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
    return pollStatus(
      () => api<WorkflowJob>("/ai/requests/" + id),
      setJob,
      setError,
      1200,
      (next) => aiRunning(next.state),
    );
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
    busy: submitting || aiRunning(job?.state),
  };
}
