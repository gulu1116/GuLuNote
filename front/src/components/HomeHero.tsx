import { useEffect, useRef, useCallback } from "react";
import { useAppearance } from "../hooks/appearance";
import { Calligraphy, MountainMoon } from "./Primitives";
export const phrases = [
  "星垂野阔",
  "空林出月",
  "万山纵游",
  "天光憔悴",
  "见秋知岁",
  "无木成林",
  "无水行舟",
  "积深不厚",
  "积年不旧",
  "不期而遇",
  "一期一会",
];
export function HomeHero() {
  const { prefs, setPrefs } = useAppearance();
  const latest = useRef({ prefs, setPrefs });
  latest.current = { prefs, setPrefs };
  const hero = useRef<HTMLElement>(null),
    slot = useRef<HTMLDivElement>(null),
    seal = useRef<HTMLSpanElement>(null),
    announce = useRef<HTMLDivElement>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined),
    generation = useRef(0),
    visible = useRef(true);
  const clear = useCallback(() => {
    clearTimeout(timer.current);
    generation.current++;
    slot.current?.getAnimations({ subtree: true }).forEach((a) => a.cancel());
    if (slot.current?.childNodes.length) slot.current.replaceChildren();
  }, []);
  const inkRect = useCallback(() => {
    const t = hero.current?.querySelector("h1");
    if (!t) return null;
    const r = t.getBoundingClientRect(),
      w = Math.min(r.width, r.height * 3),
      ih = w / 3,
      y = r.top + (r.height - ih) / 2;
    return {
      left: r.left + (w * 22) / 2172,
      right: r.left + (w * 2155) / 2172,
      top: y + (ih * 134) / 724,
      bottom: y + (ih * 563) / 724,
    };
  }, []);
  const layout = useCallback(() => {
    const ink = inkRect(),
      hr = hero.current?.getBoundingClientRect();
    if (ink && hr && seal.current) {
      seal.current.style.left =
        Math.min(hr.width - 34, ink.right - hr.left + 9) + "px";
      seal.current.style.top = ink.bottom - hr.top - 14 + "px";
    }
  }, [inkRect]);
  const spawn = useCallback(() => {
    const { prefs: p, setPrefs: save } = latest.current;
    const h = hero.current,
      s = slot.current;
    if (
      !h ||
      !s ||
      !p.clickPhraseEnabled ||
      !visible.current ||
      document.hidden ||
      document.querySelector("dialog[open]")
    )
      return;
    clear();
    const index = p.nextPhraseIndex,
      node = document.createElement("span");
    node.className = "phrase";
    node.setAttribute("aria-hidden", "true");
    node.textContent = phrases[index];
    s.append(node);
    const hr = h.getBoundingClientRect();
    const obstacles = [
      inkRect(),
      ...[".hero-seal", ".subtitle", ".eyebrow"].map((q) =>
        h.querySelector(q)?.getBoundingClientRect(),
      ),
    ].filter(Boolean) as {
      left: number;
      right: number;
      top: number;
      bottom: number;
    }[];
    let safe = false;
    for (let k = 0; k < 3; k++) {
      s.dataset.anchor = String((index + k) % 3);
      const r = node.getBoundingClientRect();
      if (
        r.left >= hr.left + 16 &&
        r.right <= hr.right - 16 &&
        r.top - 3 >= hr.top + 16 &&
        r.bottom + 6 <= hr.bottom - 16 &&
        !obstacles.some(
          (o) =>
            r.left < o.right + 8 &&
            r.right > o.left - 8 &&
            r.top < o.bottom + 8 &&
            r.bottom > o.top - 8,
        )
      ) {
        safe = true;
        break;
      }
    }
    if (!safe) {
      clear();
      return;
    }
    const next = { ...p, nextPhraseIndex: (index + 1) % phrases.length };
    latest.current.prefs = next;
    save(next);
    const token = generation.current;
    if (
      !p.reduceMotion &&
      !matchMedia("(prefers-reduced-motion: reduce)").matches
    )
      node.animate(
        [
          { opacity: 0, transform: "translateY(6px)", offset: 0 },
          { opacity: 1, transform: "translateY(0)", offset: 280 / 1800 },
          { opacity: 1, transform: "translateY(0)", offset: 1280 / 1800 },
          { opacity: 0, transform: "translateY(-3px)", offset: 1 },
        ],
        { duration: 1800, easing: "linear", fill: "forwards" },
      );
    timer.current = setTimeout(() => {
      if (token === generation.current) clear();
    }, 1800);
    return phrases[index];
  }, [clear, inkRect]);
  useEffect(() => {
    layout();
    let pressed: {
      x: number;
      y: number;
      time: number;
      moved: boolean;
      cancelled: boolean;
    } | null = null;
    const down = (e: PointerEvent) => {
      pressed = {
        x: e.clientX,
        y: e.clientY,
        time: performance.now(),
        moved: false,
        cancelled: false,
      };
    };
    const move = (e: PointerEvent) => {
      if (
        pressed &&
        Math.hypot(e.clientX - pressed.x, e.clientY - pressed.y) > 8
      )
        pressed.moved = true;
    };
    const cancel = () => {
      if (pressed) pressed.cancelled = true;
    };
    const click = (e: MouseEvent) => {
      const invalid =
        pressed &&
        (pressed.moved ||
          pressed.cancelled ||
          performance.now() - pressed.time > 650);
      pressed = null;
      if (
        e.button !== 0 ||
        e.detail === 0 ||
        invalid ||
        (e.target as Element).closest("[data-phrase-control]")
      )
        return;
      spawn();
    };
    const resize = () => {
      clear();
      layout();
    };
    const hidden = () => {
      if (document.hidden) clear();
    };
    const mq = matchMedia("(prefers-reduced-motion: reduce)");
    const obs = new IntersectionObserver(
      (entries) => {
        visible.current = entries[0].isIntersecting;
        if (!visible.current) clear();
      },
      { threshold: 0.1 },
    );
    obs.observe(hero.current!);
    const mutations = new MutationObserver(() => {
      if (document.querySelector("dialog[open]")) clear();
    });
    mutations.observe(document.body, {
      subtree: true,
      childList: true,
      attributes: true,
      attributeFilter: ["open"],
    });
    document.addEventListener("pointerdown", down, true);
    document.addEventListener("pointermove", move, true);
    document.addEventListener("pointercancel", cancel, true);
    document.addEventListener("click", click, true);
    document.addEventListener("visibilitychange", hidden);
    window.addEventListener("blur", clear);
    window.addEventListener("resize", resize);
    window.addEventListener("scroll", cancel, true);
    mq.addEventListener("change", clear);
    document.fonts.ready.then(() => {
      if (hero.current) {
        clear();
        layout();
      }
    });
    return () => {
      clear();
      obs.disconnect();
      mutations.disconnect();
      document.removeEventListener("pointerdown", down, true);
      document.removeEventListener("pointermove", move, true);
      document.removeEventListener("pointercancel", cancel, true);
      document.removeEventListener("click", click, true);
      document.removeEventListener("visibilitychange", hidden);
      window.removeEventListener("blur", clear);
      window.removeEventListener("resize", resize);
      window.removeEventListener("scroll", cancel, true);
      mq.removeEventListener("change", clear);
    };
  }, [clear, layout, spawn]);
  useEffect(() => {
    if (!prefs.clickPhraseEnabled) clear();
  }, [prefs.clickPhraseEnabled, clear]);
  return (
    <section className="hero glass" id="hero" ref={hero}>
      <div className="hero-copy">
        <div className="eyebrow">
          {new Date().toLocaleDateString("zh-CN", {
            month: "long",
            day: "numeric",
          })}{" "}
          · 把片刻留给自己
        </div>
        <h1 aria-label="风月不言说">
          <Calligraphy />
        </h1>
        <span className="seal hero-seal" aria-hidden="true" ref={seal}>
          记
        </span>
        {prefs.subtitleVisible && <p className="subtitle">让思绪，有处安放</p>}
      </div>
      <div className="hero-art" aria-hidden="true">
        <MountainMoon />
        <span className="art-caption">A QUIET PLACE TO THINK</span>
      </div>
      <div className="phrase-slot" id="phrase-slot" ref={slot} />
      <button
        className="sr"
        data-phrase-control
        onClick={() => {
          const text = spawn();
          if (text && announce.current) announce.current.textContent = text;
        }}
      >
        浮现一句
      </button>
      <div className="visually-hidden" aria-live="polite" ref={announce} />
    </section>
  );
}
