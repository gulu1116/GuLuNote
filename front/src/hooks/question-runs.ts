import { useEffect, useRef, useState } from "react";
import { recoveryScope } from "../data/session";

type Run = {
  id: string;
  sessionId?: string;
  controller: AbortController;
};

// 发送时可能还没有会话号。回执到达后，列表和停止按钮按会话号找回任务。
export function useQuestionRuns(sessionId: string) {
  const foreground = useRef<AbortController | null>(null);
  const [busy, setBusy] = useState("");
  const [runs, setRuns] = useState<Run[]>([]);
  const pending = runs.find((r) => r.id === busy || r.sessionId === sessionId);

  function leave() {
    foreground.current = null;
    setBusy("");
  }

  useEffect(() => () => foreground.current?.abort(), []);

  function begin(id: string, previous?: string) {
    const controller = new AbortController();
    const scope = recoveryScope();
    foreground.current = controller;
    setBusy(id);
    setRuns((old) => [...old, { id, controller, sessionId: previous }]);
    return {
      signal: controller.signal,
      visible: () =>
        foreground.current === controller && scope === recoveryScope(),
      bind(sid: string) {
        if (sid !== previous)
          setRuns((old) =>
            old.map((r) => (r.id === id ? { ...r, sessionId: sid } : r)),
          );
      },
      finish() {
        setRuns((old) => old.filter((r) => r.id !== id));
        if (foreground.current === controller) leave();
      },
    };
  }

  return {
    begin,
    leave,
    busy,
    pending,
    generating: runs.flatMap((r) => (r.sessionId ? [r.sessionId] : [])),
  };
}
