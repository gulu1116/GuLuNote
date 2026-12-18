import { useState, useEffect } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, capabilities } from "../data/server";
import {
  workspace,
  remember,
  shortcut,
  type Workspace,
} from "../data/workspace";
import { features } from "../data/features";
import type { Preferences } from "../data/types";
import { useLibrary } from "../data/context";
import { Icon } from "./Primitives";

export function FeatureSwitch({
  name,
  info,
  on,
  disabled,
  pending,
  toggle,
}: {
  name: string;
  info: string;
  on: boolean;
  disabled?: boolean;
  pending?: boolean;
  toggle: () => void;
}) {
  return (
    <button
      type="button"
      role="switch"
      className="feature-switch"
      aria-label={name}
      aria-checked={on}
      disabled={disabled}
      onClick={toggle}
    >
      <span>
        {name}
        {pending && <small>待保存</small>}
        <span>{info}</span>
      </span>
      <i aria-hidden="true" />
    </button>
  );
}

const groups = ["全部", "记录", "行动", "复盘", "AI", "本机"];
export function FeatureSettings({
  prefs,
  update,
  reset,
  save,
  saveRef,
  busy,
}: {
  prefs: Preferences;
  update: (p: Preferences) => void;
  reset: () => void;
  save: () => void;
  saveRef: React.Ref<HTMLButtonElement>;
  busy: boolean;
}) {
  const { mode, data, notify } = useLibrary();
  const [params] = useSearchParams();
  const focusAI = params.get("feature") === "ai";
  const [group, setGroup] = useState(focusAI ? "AI" : "全部");
  const [local, setLocal] = useState(workspace);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState("");
  const [collections, setCollections] = useState<
    { id: string; name: string }[]
  >([]);
  const cap = capabilities();
  const edit = cap?.management && cap?.settings_batch_v1;
  const original = data!.preferences;
  const pending = features.filter(([key]) => !!prefs[key] !== !!original[key]);
  function change(v: Workspace) {
    try {
      remember(v);
      setLocal(workspace());
    } catch {
      notify("本机偏好未保存，请检查浏览器存储");
    }
  }
  useEffect(() => {
    if (mode === "demo") return;
    let live = true;
    api("/ai/collections")
      .then((r) => {
        if (live) setCollections(r.items);
      })
      .catch(() => {
        if (live && workspace().start?.startsWith("collection:"))
          notify("暂时无法读取合集，已保留启动页");
      });
    return () => {
      live = false;
    };
  }, [mode]);
  const q = query.trim().toLowerCase();
  const matches = (text: string, on: boolean, hidden = false) =>
    text.toLowerCase().includes(q) &&
    (!filter ||
      (filter === "hidden" ? hidden : filter === (on ? "on" : "off")));
  const localRows = [
    ["planner", "计划与待办", "在侧栏和底部导航显示", local.planner !== false],
    ["knowledge", "知识与回顾", "在侧栏显示", local.knowledge !== false],
    ["recent", "最近打开", "记录浏览历史，关闭后保留收藏", !!local.recent],
  ] as const;
  const showLocal = group === "全部" || group === "本机";
  const rows = showLocal
    ? localRows.filter(([key, name, info, on]) =>
        matches(name + info, on, key !== "recent" && !on),
      )
    : [];
  const visible = features.filter(
    ([key, , name, category, info]) =>
      (group === "全部" || category === group) &&
      matches(
        category + name + info + (key === "aiEnabled" ? "问答" : ""),
        !!prefs[key],
      ),
  );
  const start = local.start || "home";
  const showStart =
    showLocal &&
    !filter &&
    "启动工作台行动指定合集上次文档新建快捷键时区版本历史".includes(q);
  const showAI =
    (group === "AI" || group === "全部") &&
    !filter &&
    ("ai问答服务模型规则".includes(q) || visible.some((f) => f[3] === "AI"));
  return (
    <div className="features">
      <div className="feature-filter">
        <label>
          <Icon name="search" />
          <input
            type="search"
            aria-label="搜索设置"
            placeholder="搜索功能或用途"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setGroup("全部");
            }}
          />
        </label>
        <select
          aria-label="功能状态"
          value={filter}
          onChange={(e) => {
            setFilter(e.target.value);
            if (e.target.value === "hidden") setGroup("本机");
          }}
        >
          <option value="">全部状态</option>
          <option value="on">已开启</option>
          <option value="off">已关闭</option>
          <option value="hidden">本机隐藏</option>
        </select>
      </div>
      <div className="feature-tabs" role="group" aria-label="功能分类">
        {groups.map((name) => (
          <button
            key={name}
            className="feature-tab"
            aria-pressed={name === group}
            onClick={() => {
              setGroup(name);
              if (filter === "hidden" && name !== "本机") setFilter("");
            }}
          >
            {name}
          </button>
        ))}
      </div>
      {group !== "本机" && (
        <p className="feature-help">
          {edit
            ? "按需开启，保存后对本库生效。关闭功能会保留原文和历史。"
            : "本库功能只读，请在部署机管理。本机偏好可单独修改。"}
        </p>
      )}
      {groups.slice(1, -1).map((name) => {
        const items = visible.filter((f) => f[3] === name);
        if (!items.length && !(name === "AI" && showAI)) return null;
        return (
          <section key={name}>
            <h3>{name === "AI" ? "AI 与自动化" : name}</h3>
            <div className="feature-card">
              {items.map(([key, , title, , info]) => (
                <FeatureSwitch
                  key={key}
                  name={title}
                  info={info}
                  on={!!prefs[key]}
                  pending={!!prefs[key] !== !!original[key]}
                  disabled={!edit || busy}
                  toggle={() => update({ ...prefs, [key]: !prefs[key] })}
                />
              ))}
              {name === "AI" && showAI && (
                <div className="feature-detail">
                  <Link
                    to={
                      focusAI
                        ? "/settings/ai?returnTo=/assistant"
                        : "/settings/ai"
                    }
                  >
                    配置服务与规则
                  </Link>
                  {focusAI && <Link to="/assistant">返回 AI 问答</Link>}
                  <span>
                    已验证 {cap?.feature_state?.verified?.length ?? 0} 项 ·
                    已启用 {cap?.feature_state?.enabled_rules ?? 0} 条规则
                  </span>
                </div>
              )}
            </div>
          </section>
        );
      })}
      {(rows.length > 0 || showStart) && (
        <section>
          <h3>
            本机偏好 <small>即时保存</small>
          </h3>
          <div className="feature-card">
            {rows.map(([key, name, info, on]) => (
              <FeatureSwitch
                key={key}
                name={name}
                info={info}
                on={on}
                toggle={() => change({ [key]: !on })}
              />
            ))}
            {showStart && (
              <>
                <div className="feature-detail">
                  <label htmlFor="start-page">启动页</label>
                  <select
                    id="start-page"
                    value={start}
                    onChange={(e) => change({ start: e.target.value })}
                  >
                    <option value="home">工作台</option>
                    <option value="last">上次文档</option>
                    <option value="planner">行动 · 计划</option>
                    {start.startsWith("collection:") &&
                      !collections.some(
                        (c) => start === "collection:" + c.id,
                      ) && (
                        <option disabled value={start}>
                          原合集暂不可用
                        </option>
                      )}
                    {collections.map((c) => (
                      <option key={c.id} value={"collection:" + c.id}>
                        合集 · {c.name}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="feature-detail">
                  <label htmlFor="new-key">新建笔记快捷键</label>
                  <input
                    id="new-key"
                    readOnly
                    value={local.shortcut || ""}
                    placeholder="Ctrl / ⌘ + Shift + 字母"
                    onKeyDown={(e) => {
                      if (
                        e.nativeEvent.isComposing ||
                        [
                          "Tab",
                          "Escape",
                          "Control",
                          "Meta",
                          "Shift",
                          "Alt",
                        ].includes(e.key)
                      )
                        return;
                      e.preventDefault();
                      const k = shortcut(e.nativeEvent);
                      if (k || e.key === "Backspace") change({ shortcut: k });
                      else notify("组合键已占用或不可用，退格清除");
                    }}
                  />
                </div>
                <div className="feature-detail">
                  <Link to="/settings/editor">库时区、版本与回收保留</Link>
                </div>
              </>
            )}
          </div>
          {!q && !filter && (
            <div className="feature-presets">
              导航预设
              {["轻量笔记", "项目工作", "完整工作流"].map((name, i) => (
                <button
                  className="secondary"
                  key={name}
                  onClick={() =>
                    change({
                      planner: i >= 1,
                      knowledge: i === 2,
                      undo: {
                        planner: local.planner !== false,
                        knowledge: local.knowledge !== false,
                      },
                    })
                  }
                >
                  {name}
                </button>
              ))}
              {local.undo && Object.keys(local.undo).length > 0 && (
                <button
                  className="text-button"
                  onClick={() => change({ ...local.undo, undo: undefined })}
                >
                  撤销上次预设
                </button>
              )}
            </div>
          )}
        </section>
      )}
      {!visible.length && !showAI && !showStart && !rows.length && (
        <p className="feature-empty">
          没有匹配的设置{" "}
          <button
            className="text-button"
            onClick={() => {
              setFilter("");
              setQuery("");
              setGroup("全部");
            }}
          >
            清除筛选
          </button>
        </p>
      )}
      {pending.length > 0 && (
        <div className="feature-save">
          <span role="status">{pending.length} 项待保存</span>
          <button className="text-button" disabled={busy} onClick={reset}>
            还原
          </button>
          <button
            ref={saveRef}
            className="primary"
            disabled={!edit || busy}
            onClick={save}
          >
            {busy ? "保存中…" : "预览并保存"}
          </button>
        </div>
      )}
    </div>
  );
}
