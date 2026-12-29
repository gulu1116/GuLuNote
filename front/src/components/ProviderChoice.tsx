import { useEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { api } from "../data/session";
import { type Provider, providerReady, providerStatus } from "../lib/providers";
import { ErrorMessage } from "./Primitives";
export function ProviderChoice({
  onSelect,
  needsAgent,
  selectedId,
  disabled = false,
}: {
  needsAgent?: boolean;
  selectedId?: string;
  disabled?: boolean;
  onSelect?: (p: Provider | undefined) => void;
}) {
  const [items, setItems] = useState<Provider[]>([]),
    [value, setValue] = useState(
      () => localStorage.getItem("gulunote.provider") || "",
    ),
    [error, setError] = useState("");
  const frozen = useRef(disabled);
  frozen.current = disabled;
  const latest = useRef(onSelect);
  latest.current = onSelect;
  const navigate = useNavigate();
  const location = useLocation();
  const generation = useRef(0);
  const load = async () => {
    if (frozen.current && selectedId) return;
    const run = ++generation.current;
    try {
      const r = await api<{ items: Provider[] }>("/providers");
      if (run !== generation.current || (frozen.current && selectedId)) return;
      setItems(r.items);
      setError("");
      const saved = selectedId ?? localStorage.getItem("gulunote.provider");
      const chosen =
        r.items.find((p) => p.id === saved) ||
        r.items.find((p) => providerReady(p, needsAgent)) ||
        r.items[0];
      if (chosen) {
        setValue(chosen.id);
        localStorage.setItem("gulunote.provider", chosen.id);
      } else {
        setValue("");
        localStorage.removeItem("gulunote.provider");
      }
      latest.current?.(chosen);
    } catch (e) {
      if (run !== generation.current || (frozen.current && selectedId)) return;
      setError((e as Error).message);
      latest.current?.(undefined);
    }
  };
  useEffect(() => {
    void load();
    window.addEventListener("gulunote:providers", load);
    window.addEventListener("focus", load);
    return () => {
      generation.current++;
      window.removeEventListener("gulunote:providers", load);
      window.removeEventListener("focus", load);
    };
  }, [needsAgent, selectedId]);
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
          localStorage.setItem("gulunote.provider", e.target.value);
          latest.current?.(items.find((p) => p.id === e.target.value));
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
      <button
        className="text-button"
        disabled={disabled}
        onClick={() =>
          navigate(
            `/settings/ai?returnTo=${encodeURIComponent(location.pathname + location.search)}`,
          )
        }
      >
        {items.length ? "管理 AI 服务" : "连接 AI"}
      </button>
    </div>
  );
}
