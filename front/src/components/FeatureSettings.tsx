import { useState, useEffect } from "react";
import { Link } from "react-router-dom";
import { api, capabilities } from "../data/server";
import {
  workspace,
  remember,
  shortcut,
  type Workspace,
} from "../data/workspace";
import type { Preferences } from "../data/types";
import { useLibrary } from "../data/context";

export function FeatureSettings({
  prefs,
  update,
  save,
  saveRef,
  busy,
}: {
  prefs: Preferences;
  update: (v: Preferences) => void;
  save: () => void;
  saveRef: React.Ref<HTMLButtonElement>;
  busy: boolean;
}) {
  const { mode } = useLibrary();
  const [local, setLocal] = useState(workspace);
  const [message, setMessage] = useState("");
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState("");
  const [collections, setCollections] = useState<
    { id: string; name: string }[]
  >([]);
  const cap = capabilities();
  const edit = cap?.management && cap?.settings_batch_v1;
  const change = (v: Workspace) => {
    try {
      remember(v);
      setLocal(workspace());
      setMessage("本机偏好已保存");
    } catch {
      setMessage("本机偏好未保存，请检查浏览器存储");
    }
  };
  useEffect(() => {
    if (mode === "demo") return;
    let live = true;
    api("/ai/collections")
      .then((r) => {
        if (live) setCollections(r.items);
      })
      .catch(() => {
        if (live) setMessage("合集读取失败，已保留启动目标");
      });
    return () => {
      live = false;
    };
  }, [mode]);
  const show = (text: string, on = true, hidden = false) =>
    text.includes(query) &&
    (!filter ||
      (filter === "hidden" ? hidden : filter === (on ? "on" : "off")));
  const start = local.start || "home";
  const missing =
    start.startsWith("collection:") &&
    !collections.some((c) => start === "collection:" + c.id);
  return (
    <>
      <label>
        搜索设置
        <input
          className="form-input"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
      </label>
      <select
        aria-label="功能状态"
        className="form-input"
        value={filter}
        onChange={(e) => setFilter(e.target.value)}
      >
        <option value="">全部状态</option>
        <option value="on">已开启</option>
        <option value="off">已关闭</option>
        <option value="hidden">本机隐藏</option>
      </select>
      <p role="status">{message}</p>
      <div className="settings-fields">
        <fieldset>
          <legend>基础 · 本机</legend>
          {show("启动工作台行动指定合集上次文档") && (
            <label>
              启动页
              <select
                className="form-input"
                value={start}
                onChange={(e) => change({ start: e.target.value })}
              >
                <option value="home">工作台</option>
                <option value="last">上次文档</option>
                <option value="planner">行动 · 计划</option>
                {missing && (
                  <option disabled value={start}>
                    请核对原目标 {start}
                  </option>
                )}
                {collections.map((c) => (
                  <option key={c.id} value={"collection:" + c.id}>
                    合集 · {c.name}
                  </option>
                ))}
              </select>
            </label>
          )}
          {show("时间时区版本保留历史") && (
            <Link to="/settings/editor">库时区、版本与回收保留</Link>
          )}
          {show("新建快捷键") && (
            <label>
              新建笔记快捷键
              <input
                className="form-input"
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
                  if (k) change({ shortcut: k });
                  else if (e.key === "Backspace") change({ shortcut: "" });
                  else setMessage("组合键已占用或不可用，退格清除");
                }}
              />
            </label>
          )}
        </fieldset>
        <fieldset>
          <legend>工作管理 · 本机入口</legend>
          {(["planner", "knowledge"] as const).map((k, i) => {
            const name = i ? "知识与回顾" : "计划与待办";
            return (
              show(name, local[k] !== false, local[k] === false) && (
                <label key={k}>
                  <input
                    type="checkbox"
                    checked={local[k] !== false}
                    onChange={(e) => change({ [k]: e.target.checked })}
                  />
                  {name} · 隐藏后仍可从更多打开
                </label>
              )
            );
          })}
          {edit && (
            <>
              <p>
                预设仅调整已交付的可选入口。自动规则、采集、通知、网络、AI
                和外部工具保持不变。
              </p>
              {["轻量笔记", "项目工作", "完整工作流"].map((name, i) => (
                <button
                  key={name}
                  className="secondary"
                  onClick={() => {
                    const visible = i !== 0;
                    if (
                      window.confirm(
                        name +
                          " · 本机" +
                          (visible ? "显示" : "隐藏") +
                          "计划与知识入口，当前没有可随预设变更的库级模块。",
                      )
                    )
                      change({
                        planner: visible,
                        knowledge: visible,
                        undo: {
                          planner: local.planner !== false,
                          knowledge: local.knowledge !== false,
                        },
                      });
                  }}
                >
                  {name}
                </button>
              ))}
              {local.undo && (
                <button
                  className="secondary"
                  onClick={() => {
                    if (
                      window.confirm(
                        "仅恢复未后改的本机入口 " +
                          Object.keys(local.undo!).join("、"),
                      )
                    )
                      change({ ...local.undo, undo: undefined });
                  }}
                >
                  撤销上次预设
                </button>
              )}
            </>
          )}
        </fieldset>
        <fieldset>
          <legend>记录与回顾 · 本机</legend>
          {show("最近打开", !!local.recent) && (
            <label>
              <input
                type="checkbox"
                checked={!!local.recent}
                onChange={(e) => change({ recent: e.target.checked })}
              />
              最近打开 · 停止记录后保留收藏
            </label>
          )}
        </fieldset>
        <fieldset>
          <legend>效率 · 本机</legend>
          {show("面板布局宽度") && (
            <p>导航和工具栏可用方向键调宽，双击恢复默认宽度。</p>
          )}
        </fieldset>
        <fieldset>
          <legend>记录、行动与工具 · 本库</legend>
          {(
            [
              ["periodEnabled", "日记录"],
              ["captureEnabled", "速记"],
              ["inlineTodosEnabled", "文内待办"],
              ["projectsEnabled", "项目与领域"],
              ["templatesEnabled", "模板"],
              ["clipsEnabled", "剪藏"],
              ["viewsEnabled", "进阶视图"],
              ["reportsEnabled", "报表"],
              ["remindersEnabled", "提醒"],
              ["focusEnabled", "专注计时"],
              ["habitsEnabled", "习惯打卡"],
              ["writingEnabled", "写作草稿与冲刺"],
              ["occasionsEnabled", "倒数与纪念日"],
              ["handoffEnabled", "提议与离线交接"],
              ["wordHistoryEnabled", "记录字数变化"],
              ["activityHistoryEnabled", "记录活跃分钟"],
            ] as const
          ).map(
            ([key, label]) =>
              show(label, !!prefs[key]) && (
                <label key={key}>
                  <input
                    type="checkbox"
                    checked={!!prefs[key]}
                    disabled={!edit || busy}
                    onChange={(e) =>
                      update({ ...prefs, [key]: e.target.checked })
                    }
                  />
                  {label}
                </label>
              ),
          )}
          <p>关闭后保留原文和历史。字数与活跃分钟默认不记录，开启后只统计新编辑。</p>
        </fieldset>
        <fieldset>
          <legend>AI 与自动化 · 本库</legend>
          <p>{edit ? "由部署机管理" : "只读，请在支持整批设置的部署机管理"}</p>
          {show("AI 调用", !!cap?.ai) && (
            <label>
              <input
                disabled={!edit || busy}
                type="checkbox"
                checked={!!prefs.aiEnabled}
                onChange={(e) =>
                  update({ ...prefs, aiEnabled: e.target.checked })
                }
              />
              AI 调用 · 关闭后仍可查历史
            </label>
          )}
          {show("自动整理", !!cap?.feature_state?.automation) && (
            <label>
              <input
                disabled={!edit || busy}
                type="checkbox"
                checked={!!prefs.automationEnabled}
                onChange={(e) =>
                  update({ ...prefs, automationEnabled: e.target.checked })
                }
              />
              自动整理 · 依赖已验证的 AI 服务，需逐条复核
            </label>
          )}
          <p>
            当前生效 · AI {cap?.ai ? "开" : "关"}，自动整理{" "}
            {cap?.feature_state?.automation ? "开" : "关"}，
            {cap?.feature_state?.enabled_rules ?? 0} 条已启用规则
          </p>
          <Link to="/settings/ai">
            配置服务与规则 · 已验证 {cap?.feature_state?.verified?.length ?? 0}{" "}
            项
          </Link>
          <button
            ref={saveRef}
            className="primary"
            disabled={!edit || busy}
            onClick={save}
          >
            预览并保存库设置
          </button>
        </fieldset>
      </div>
    </>
  );
}
