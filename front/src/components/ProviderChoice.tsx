import { textButton } from "./buttons";
import { useLatest } from "../hooks/latest";
import { useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { api, libraryScope, subscribeSession } from "../data/session";
import {
  type Provider,
  providerReady,
  providerStatus,
  rememberProvider,
  savedProvider,
  watchProviders,
} from "../lib/providers";
import { ErrorMessage } from "./Primitives";
export function ProviderChoice({
  onSelect,
  needsAgent,
  selectedId,
  disabled = false,
}: {
  needsAgent: boolean;
  selectedId?: string;
  disabled?: boolean;
  onSelect: (p: Provider | undefined) => void;
}) {
  const [items, setItems] = useState<Provider[]>([]),
    [value, setValue] = useState(() => savedProvider() || ""),
    [error, setError] = useState("");
  const frozen = useLatest(disabled);
  const latest = useLatest(onSelect);
  const navigate = useNavigate();
  const location = useLocation();
  const generation = useRef(0);
  const library = useSyncExternalStore(subscribeSession, libraryScope, libraryScope);
  const previous = useRef(library);
  useLayoutEffect(() => {
    if (previous.current === library) return;
    previous.current = library;
    generation.current++;
    setItems([]);
    setValue("");
    setError("");
    latest.current(undefined);
  }, [library]);
  const load = async () => {
    if (library !== libraryScope() || (frozen.current && selectedId)) return;
    const run = ++generation.current;
    const stale = () =>
      run !== generation.current || library !== libraryScope() || (frozen.current && selectedId);
    try {
      const r = await api<{ items: Provider[] }>("/providers");
      if (stale()) return;
      setItems(r.items);
      setError("");
      const saved = selectedId ?? savedProvider();
      const chosen =
        r.items.find((p) => p.id === saved) ||
        r.items.find((p) => providerReady(p, needsAgent)) ||
        r.items[0];
      setValue(chosen?.id ?? "");
      rememberProvider(chosen?.id);
      latest.current(chosen);
    } catch (e) {
      if (stale()) return;
      setError((e as Error).message);
      latest.current(undefined);
    }
  };
  useEffect(
    () => watchProviders(load, generation),
    [library, needsAgent, selectedId],
  );
  return (
    <div className="provider-choice">
      <ErrorMessage message={error} retry={() => void load()} />
      <select
        className="secondary"
        aria-label="服务商与模型"
        disabled={disabled}
        value={selectedId ?? value}
        onChange={(e) => {
          setValue(e.target.value);
          rememberProvider(e.target.value);
          latest.current(items.find((p) => p.id === e.target.value));
        }}
      >
        <option value="">选择 AI 服务</option>
        {items.map((p) => (
          <option value={p.id} key={p.id}>
            {[p.display_name, p.model, providerStatus(p, needsAgent)]
              .filter(Boolean)
              .join(" · ")}
          </option>
        ))}
      </select>
      {textButton(
        items.length ? "管理 AI 服务" : "连接 AI",
        () =>
          navigate(
            `/settings/ai?returnTo=${encodeURIComponent(location.pathname + location.search)}`,
          ),
        disabled,
      )}
    </div>
  );
}
