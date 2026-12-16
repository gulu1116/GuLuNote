import { useState } from "react";
import { useAppearance } from "../hooks/appearance";
import { useUnsavedChanges } from "../hooks/unsaved";
import { useLibrary } from "../data/context";
import { ErrorMessage } from "./Primitives";

export function ReadingSettings() {
  const { prefs, setPrefs } = useAppearance();
  const { data, run, notify } = useLibrary();
  const [draft, setDraft] = useState(data!.preferences),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  useUnsavedChanges(
    JSON.stringify(draft) !== JSON.stringify(data!.preferences),
  );
  return (
    <div className="settings-content">
      <h2>阅读与显示</h2>
      <div className="settings-fields">
        <label>
          明暗模式
          <select
            className="form-input"
            aria-label="明暗模式"
            value={prefs.colorMode}
            onChange={(e) =>
              setPrefs({
                ...prefs,
                colorMode: e.target.value as typeof prefs.colorMode,
                glassEnabled: false,
                clickPhraseEnabled: false,
              })
            }
          >
            <option value="light">浅色</option>
            <option value="dark">深色</option>
            <option value="system">跟随系统</option>
          </select>
        </label>
        <label>
          阅读字号：{draft.fontSize}px
          <input
            aria-label="阅读字号"
            type="range"
            className="form-input"
            min="15"
            max="24"
            value={draft.fontSize}
            onChange={(e) =>
              setDraft({ ...draft, fontSize: Number(e.target.value) })
            }
          />
        </label>
        <label>
          阅读宽度
          <select
            className="form-input"
            value={draft.readingWidth}
            onChange={(e) =>
              setDraft({ ...draft, readingWidth: Number(e.target.value) })
            }
          >
            {[680, 760, 820].map((w) => (
              <option value={w} key={w}>
                {w} 像素
              </option>
            ))}
          </select>
        </label>
      </div>
      <p className="inline-note">
        使用清晰的纸面布局。导航、目录和侧面板边缘均可拖动调宽，双击边缘可恢复宽度。
      </p>
      <ErrorMessage message={error} />
      <button
        className="primary"
        disabled={busy}
        onClick={async () => {
          setBusy(true);
          setError("");
          try {
            await run({
              type: "preferences",
              preferences: draft,
              form: "appearance",
            });
            notify("阅读设置已保存");
          } catch (e) {
            setError((e as Error).message);
          } finally {
            setBusy(false);
          }
        }}
      >
        保存阅读设置
      </button>
    </div>
  );
}
