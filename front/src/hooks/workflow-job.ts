import { useEffect, useState } from "react";
import { api, write, getLibraryEpoch } from "../data/session";
import { writeRecoverable } from "../data/requests";
import { useSubmission } from "./submission";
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
  const [job, setJob] = useState<WorkflowJob>();
  const { busy: submitting, error, setError, submit } = useSubmission();
  const [storageNotice, setStorageNotice] = useState("");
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
  const start = (body: Record<string, unknown>) =>
    submit(
      () => writeRecoverable("/ai/questions", body, context),
      ({ request_id }) => {
        setJob(undefined);
        setId(request_id);
        try {
          localStorage.setItem(key, request_id);
          setStorageNotice("");
        } catch {
          setStorageNotice(
            "任务已提交，但浏览器不能保存恢复位置；请先在此页查看结果，再检查浏览器存储空间。",
          );
        }
      },
    );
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
