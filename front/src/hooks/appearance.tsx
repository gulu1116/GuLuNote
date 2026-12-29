import {
  createContext,
  useContext,
  useEffect,
  useState,
  type ReactNode,
} from "react";
import type { Appearance } from "../data/types";
import { useMediaState } from "./media";

// 旧外观备份仍需保留这些选项，但已不再加载背景资源。
const backgrounds: Record<Appearance["backgroundId"], true> = {
  wild: true,
  forest: true,
  cloud: true,
  lake: true,
};

function mode(value?: string): Appearance["colorMode"] {
  return value === "light" || value === "dark" ? value : "system";
}

export function normalizeAppearance(x: Partial<Appearance>): Appearance {
  const { backgroundId, transparency = 28, nextPhraseIndex = 0 } = x;
  return {
    glassEnabled: false,
    backgroundId:
      backgroundId && backgroundId in backgrounds ? backgroundId : "wild",
    transparency:
      Number.isFinite(transparency) && transparency >= 0 && transparency <= 60
        ? transparency
        : 28,
    colorMode: mode(x.colorMode),
    titleAssetId: "fengyue-final",
    subtitleVisible:
      typeof x.subtitleVisible === "boolean" ? x.subtitleVisible : true,
    clickPhraseEnabled: false,
    reduceMotion: x.reduceMotion === true,
    nextPhraseIndex:
      Number.isInteger(nextPhraseIndex) &&
      nextPhraseIndex >= 0 &&
      nextPhraseIndex < 11
        ? nextPhraseIndex
        : 0,
  };
}

function load() {
  try {
    return normalizeAppearance(
      JSON.parse(localStorage.getItem("gulunote.appearance") || "{}"),
    );
  } catch {
    return normalizeAppearance({});
  }
}
const Context = createContext<{
  colorMode: Appearance["colorMode"];
  setColorMode: (value: string) => void;
  storageError: string;
}>(null!);
export function AppearanceProvider({ children }: { children: ReactNode }) {
  const [prefs, update] = useState(load);
  const [systemDark] = useMediaState("(prefers-color-scheme: dark)");
  const [storageError, setStorageError] = useState("");
  const setColorMode = (value: string) => {
    const next = { ...prefs, colorMode: mode(value) };
    update(next);
    try {
      localStorage.setItem("gulunote.appearance", JSON.stringify(next));
      setStorageError("");
    } catch {
      setStorageError("外观设置未能保存在此浏览器，刷新后可能恢复默认值");
    }
  };
  const { colorMode } = prefs;
  const dark = colorMode === "dark" || (colorMode === "system" && systemDark);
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
    <Context.Provider value={{ colorMode, setColorMode, storageError }}>
      {children}
    </Context.Provider>
  );
}
export const useAppearance = () => useContext(Context);
