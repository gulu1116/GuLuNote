import {
  createContext,
  useContext,
  useEffect,
  useState,
  type ReactNode,
} from "react";
import type { Appearance } from "../data/types";
export const defaults: Appearance = {
  glassEnabled: false,
  backgroundId: "wild",
  transparency: 28,
  colorMode: "system",
  titleAssetId: "fengyue-final",
  subtitleVisible: true,
  clickPhraseEnabled: false,
  reduceMotion: false,
  nextPhraseIndex: 0,
};
// 仅兼容历史备份的字段；装饰组件已归档，不参与当前界面。
const scenes = {
  wild: { name: "山野", position: "50% 48%" },
  forest: { name: "林间", position: "50% 22%" },
  cloud: { name: "暮云", position: "50% 56%" },
  lake: { name: "湖山", position: "50% 50%" },
};
export function normalizeAppearance(x: Partial<Appearance>): Appearance {
  return {
    ...defaults,
    ...Object.fromEntries(
      Object.entries(x).filter(
        ([k, v]) =>
          k in defaults && typeof v === typeof defaults[k as keyof Appearance],
      ),
    ),
    backgroundId:
      x.backgroundId && x.backgroundId in scenes ? x.backgroundId : "wild",
    transparency:
      Number.isFinite(x.transparency) &&
      x.transparency! >= 0 &&
      x.transparency! <= 60
        ? x.transparency!
        : 28,
    colorMode: ["light", "dark", "system"].includes(x.colorMode || "")
      ? x.colorMode!
      : "system",
    nextPhraseIndex:
      Number.isInteger(x.nextPhraseIndex) &&
      x.nextPhraseIndex! >= 0 &&
      x.nextPhraseIndex! < 11
        ? x.nextPhraseIndex!
        : 0,
    titleAssetId: "fengyue-final",
    glassEnabled: false,
    clickPhraseEnabled: false,
  } as Appearance;
}
function load() {
  try {
    return normalizeAppearance(
      JSON.parse(localStorage.getItem("gulunote.appearance") || "{}"),
    );
  } catch {
    return defaults;
  }
}
const Context = createContext<{
  prefs: Appearance;
  setPrefs: (p: Appearance) => void;
  dark: boolean;
  storageError: string;
}>(null!);
export function AppearanceProvider({ children }: { children: ReactNode }) {
  const [prefs, update] = useState(load),
    [systemDark, setSystemDark] = useState(
      matchMedia("(prefers-color-scheme: dark)").matches,
    ),
    [storageError, setStorageError] = useState("");
  const setPrefs = (p: Appearance) => {
    const next = normalizeAppearance(p);
    update(next);
    try {
      localStorage.setItem("gulunote.appearance", JSON.stringify(next));
      setStorageError("");
    } catch {
      setStorageError("外观设置未能保存在此浏览器，刷新后可能恢复默认值");
    }
  };
  const dark =
    prefs.colorMode === "dark" || (prefs.colorMode === "system" && systemDark);
  useEffect(() => {
    const mq = matchMedia("(prefers-color-scheme: dark)");
    const fn = () => setSystemDark(mq.matches);
    mq.addEventListener("change", fn);
    return () => mq.removeEventListener("change", fn);
  }, []);
  useEffect(() => {
    document.documentElement.style.colorScheme = dark ? "dark" : "light";
    document.documentElement.style.backgroundColor = dark
      ? "#1b1c1f"
      : "#f5f6f8";
    // 浏览器地址栏与顶栏同色。
    document
      .querySelector('meta[name="theme-color"]')
      ?.setAttribute("content", dark ? "#26272b" : "#ffffff");
    document.documentElement.classList.toggle("dark", dark);
    document.body.classList.toggle("dark", dark);
    document.body.classList.add("paper");
    // 动画默认跟随系统“减少动态效果”设置；旧外观备份里的显式关闭仍然有效。
    document.body.classList.toggle("reduce-motion", prefs.reduceMotion);
    document.body.style.setProperty("--alpha", "1");
  }, [dark, prefs.reduceMotion]);
  return (
    <Context.Provider value={{ prefs, setPrefs, dark, storageError }}>
      {children}
    </Context.Provider>
  );
}
export const useAppearance = () => useContext(Context);
