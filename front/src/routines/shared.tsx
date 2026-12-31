import { useLatest } from "../hooks/latest";
import { watchRefresh } from "../lib/observe";
import { useCallback, useEffect, useRef, useState } from "react";
import { useAccessView } from "../hooks/access-view";
import { api, write } from "../data/session";
import "./routines.css";

export const percent = (count: number, total: number) =>
  total ? Math.round((count / total) * 100) + "%" : "—";

export type Clock = {
  today: string;
  timezone: string;
  received: number;
};
export function useRoutine<T extends Clock>(
  path: string,
  query: string,
  interval: number,
) {
  const [data, setData] = useState<T>();
  const [actionError, setError] = useState("");
  const [readError, setReadError] = useState("");
  const error = actionError || readError;
  const [disconnected, setDisconnected] = useState(false);
  const [busy, setBusy] = useState(false);
  const version = useRef(0),
    working = useRef(false);
  const { current } = useAccessView(path);
  const reload = useCallback(async () => {
    if (!current()) return;
    const n = ++version.current;
    try {
      const result = await api<T>(path + query);
      if (n === version.current && current()) {
        setData({ ...result, received: performance.now() });
        setDisconnected(false);
        setReadError("");
      }
    } catch (err) {
      if (n === version.current && current()) {
        setDisconnected(true);
        setReadError((err as Error).message);
      }
    }
  }, [current, path, query]);
  const latestReload = useLatest(reload);
  useEffect(() => {
    void reload();
    const visible = () => {
      if (!document.hidden) void reload();
    };
    const stop = watchRefresh(visible, ["online", "focus", "visibilitychange"], interval);
    return () => {
      ++version.current;
      stop();
    };
  }, [reload, interval]);
  async function submit(fields: object, suffix = "") {
    if (working.current || !current()) return;
    working.current = true;
    setBusy(true);
    setError("");
    let result;
    try {
      result = await write(path + suffix, fields);
    } catch (err) {
      if (current()) setError((err as Error).message);
    } finally {
      if (current()) await latestReload.current();
      working.current = false;
    }
    if (current()) {
      setBusy(false);
      return result;
    }
  }
  const warning = error ? (
    <div className="rt-error" role="alert">
      {error}{" "}
      <button
        type="button"
        onClick={() => {
          setError("");
          void reload();
        }}
      >
        {disconnected ? "重连" : "刷新"}
      </button>
    </div>
  ) : null;
  return { data, busy, error, warning, disconnected, reload, submit };
}
