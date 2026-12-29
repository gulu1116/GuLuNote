import { useCallback, useEffect, useRef, useState } from "react";
import { api, libraryScope, write } from "../data/session";
import "./routines.css";

export const moveDay = (iso: string, n: number) =>
  new Date(Date.parse(iso) + n * 86400000).toISOString().slice(0, 10);
export const percent = (count: number, total: number) =>
  total ? Math.round((count / total) * 100) + "%" : "—";

export type Clock = {
  today: string;
  as_of: string;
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
  const scope = libraryScope();
  const reload = useCallback(async () => {
    const n = ++version.current;
    try {
      const result = await api<T>(path + query);
      if (n === version.current && scope === libraryScope()) {
        setData({ ...result, received: performance.now() });
        setDisconnected(false);
        setReadError("");
      }
    } catch (err) {
      if (n === version.current) {
        setDisconnected(true);
        setReadError((err as Error).message);
      }
    }
  }, [scope, path, query]);
  useEffect(() => {
    void reload();
    const visible = () => {
      if (!document.hidden) void reload();
    };
    const timer = window.setInterval(visible, interval);
    window.addEventListener("online", visible);
    window.addEventListener("focus", visible);
    document.addEventListener("visibilitychange", visible);
    return () => {
      ++version.current;
      clearInterval(timer);
      window.removeEventListener("online", visible);
      window.removeEventListener("focus", visible);
      document.removeEventListener("visibilitychange", visible);
    };
  }, [reload, interval]);
  async function submit(fields: object, suffix = "") {
    if (working.current || scope !== libraryScope()) return;
    working.current = true;
    setBusy(true);
    setError("");
    try {
      return await write(path + suffix, fields);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      await reload();
      working.current = false;
      setBusy(false);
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
