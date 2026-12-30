import { useEffect, useLayoutEffect, useState } from "react";
import { api, write, getLibraryEpoch } from "../data/session";
import { useAccessView } from "./access-view";
import { writeRecoverable } from "../data/requests";
import { useLatest } from "./latest";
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
  const { current } = useAccessView(key);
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
  const [request, setRequest] = useState<{ id: string }>();
  const active = useLatest(request);
  useLayoutEffect(() => {
    setRequest({ id: storedId() });
    setJob(undefined);
    setError("");
    setStorageNotice("");
  }, [current]);
  useEffect(() => {
    if (!request?.id) return;
    const { id } = request;
    return pollStatus(
      () => api<WorkflowJob>("/ai/requests/" + id),
      setJob,
      setError,
      1200,
      (next) => aiRunning(next.state),
    );
  }, [request]);
  const start = (body: Record<string, unknown>) => {
    if (!current()) return;
    return submit(
      async () => {
        try {
          return await writeRecoverable("/ai/questions", body, context);
        } catch (e) {
          if (current()) throw e;
        }
      },
      (result) => {
        if (!result) return;
        // Persist the originating workflow even when the user has moved on.
        try {
          localStorage.setItem(key, result.request_id);
          if (current()) setStorageNotice("");
        } catch {
          if (current()) setStorageNotice(
            "任务已提交，但浏览器不能保存恢复位置；请先在此页查看结果，再检查浏览器存储空间。",
          );
        }
        if (!current()) return;
        setJob(undefined);
        setRequest({ id: result.request_id });
      },
    );
  };
  const cancel = async () => {
    const same = () => current() && active.current === request;
    if (!request?.id || !same()) return;
    try {
      await write("/ai/requests/" + request.id + "/cancel");
      if (!same()) return;
      const next = await api<WorkflowJob>("/ai/requests/" + request.id);
      if (!same()) return;
      setJob(next);
      // Retire an outstanding poll only after observing a terminal status.
      if (!aiRunning(next.state)) setRequest(undefined);
    } catch (e) {
      if (same()) setError((e as Error).message);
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
