import { useState, type CSSProperties } from "react";
import { useAppearance, defaults, scenes } from "../hooks/appearance";
import { Modal, MountainMoon, Calligraphy } from "./Primitives";
export function AppearanceDialog({ onClose }: { onClose: () => void }) {
  const { prefs, setPrefs } = useAppearance();
  const [draft, setDraft] = useState(prefs);
  const change = (key: keyof typeof draft, value: unknown) =>
    setDraft((s) => ({ ...s, [key]: value }));
  const dark = draft.colorMode === "dark";
  const checks: [keyof typeof draft, string, string][] = [
    ["glassEnabled", "玻璃质感", "让景色透进界面；关闭后回到默认纸色。"],
    ["subtitleVisible", "显示附属字样", "控制主题下方的“让思绪，有处安放”。"],
    [
      "clickPhraseEnabled",
      "主页点击题词",
      "默认留白；点击主页后，四字词在合适的留白处轻显，片刻后淡去。",
    ],
    [
      "reduceMotion",
      "减少动态效果",
      "开启后仅即时显示与收起，不做淡变或位移。",
    ],
  ];
  const checkbox = (i: number) => {
    const [key, label, desc] = checks[i];
    return (
      <div className="setting" key={key}>
        <label className="setting-label">
          {label}
          <input
            type="checkbox"
            checked={draft[key] as boolean}
            onChange={(e) => change(key, e.target.checked)}
          />
        </label>
        <p>{desc}</p>
      </div>
    );
  };
  return (
    <Modal
      title="外观与题字"
      wide
      onClose={onClose}
      footer={
        <>
          <button
            className="text-button"
            onClick={() =>
              setDraft({
                ...defaults,
                glassEnabled: false,
                clickPhraseEnabled: draft.clickPhraseEnabled,
                reduceMotion: draft.reduceMotion,
                nextPhraseIndex: draft.nextPhraseIndex,
              })
            }
          >
            恢复默认外观
          </button>
          <div>
            <button className="secondary" onClick={onClose}>
              取消
            </button>
            <button
              className="primary"
              onClick={() => {
                setPrefs({ ...draft, nextPhraseIndex: prefs.nextPhraseIndex });
                onClose();
              }}
            >
              应用外观
            </button>
          </div>
        </>
      }
    >
      <div className="settings-body">
        <section>
          {checkbox(0)}
          <div className="setting">
            <div className="setting-label">
              图片主题<small>只改变环境，不改变内容</small>
            </div>
            <div className="scene-options">
              {Object.entries(scenes).map(([id, s]) => (
                <button
                  key={id}
                  className={`scene-choice ${draft.backgroundId === id ? "active" : ""}`}
                  disabled={!draft.glassEnabled}
                  aria-label={`选择${s.name}`}
                  aria-pressed={draft.backgroundId === id}
                  onClick={() => change("backgroundId", id)}
                >
                  <img
                    src={`/assets/backgrounds/${id}.jpg`}
                    style={{ objectPosition: s.position }}
                    alt=""
                  />
                  <span>{s.name}</span>
                </button>
              ))}
            </div>
          </div>
          <div className="setting">
            <div className="setting-label">
              玻璃透明度<small>文字保持清晰</small>
            </div>
            <div className="range">
              <input
                aria-label="玻璃透明度"
                type="range"
                min="0"
                max="60"
                value={draft.transparency}
                disabled={!draft.glassEnabled}
                onChange={(e) => change("transparency", +e.target.value)}
              />
              <output>{draft.transparency}%</output>
            </div>
          </div>
          <div className="setting">
            <div className="setting-label">明暗模式</div>
            <div className="segmented">
              {(["light", "dark"] as const).map((m, i) => (
                <button
                  key={m}
                  className={draft.colorMode === m ? "selected" : ""}
                  aria-pressed={draft.colorMode === m}
                  onClick={() => change("colorMode", m)}
                >
                  {i ? "夜读" : "浅色"}
                </button>
              ))}
            </div>
          </div>
          {checkbox(1)}
          {checkbox(2)}
          {checkbox(3)}
        </section>
        <aside className="preview-wrap">
          <div className="preview-label">局部预览 · 应用后生效</div>
          <div
            className="mini-scene"
            style={{
              backgroundImage: draft.glassEnabled
                ? `url('/assets/backgrounds/${draft.backgroundId}.jpg')`
                : "none",
              backgroundColor: dark ? "#182721" : "#f5f2eb",
              backgroundPosition: scenes[draft.backgroundId].position,
            }}
          >
            <div
              className="mini-hero"
              style={
                {
                  background: `rgba(${dark ? "32,53,45" : "255,254,250"},${draft.glassEnabled ? 1 - draft.transparency / 100 : 1})`,
                  color: dark ? "#ecede3" : "#263d38",
                  "--ink": dark ? "#ecede3" : "#263d38",
                } as CSSProperties
              }
            >
              <h3 aria-label="风月不言说">
                <Calligraphy />
              </h3>
              <p
                style={{
                  visibility: draft.subtitleVisible ? "visible" : "hidden",
                  color: dark ? "#c8d2c5" : "#586760",
                }}
              >
                让思绪，有处安放
              </p>
              <div className="mini-art">
                <MountainMoon />
              </div>
            </div>
            <div className="mini-card">
              <div className="mini-line" />
              <div className="mini-line" style={{ width: "58%" }} />
              <div className="mini-line" style={{ width: "73%" }} />
            </div>
          </div>
          <p className="preview-note">
            通透的外壳，安静的文字。
            <br />
            编辑区仍保留稳定纸面。
            <br />
            <br />
            应用后保存在此浏览器，取消不更改当前外观。
          </p>
        </aside>
      </div>
    </Modal>
  );
}
