import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { api, write, libraryScope } from "../data/session";
import { Icon, PageHead, ErrorMessage } from "../components/Primitives";
import { starIndex, type Snapshot } from "../resources/model";
import { Clippings, Collect } from "../resources/Clippings";
import { Deliveries, Files } from "../resources/Deliveries";
import { Favorites, Views } from "../resources/Views";
import "../resources/resources.css";

export default function Resources() {
  const { pathname, search } = useLocation();
  const [, , selected, id] = pathname.split("/");
  const clip = new URLSearchParams(search).get("clip");

  const [data, set] = useState<Snapshot>(),
    [error, fail] = useState(""),
    [busy, setBusy] = useState(false),
    [newClip, collect] = useState(false);
  const tab = selected || (clip || data?.enabled.clips ? "clips" : "outcomes");
  const sequence = useRef(0),
    lock = useRef(false),
    key = libraryScope();
  async function refresh() {
    const seq = ++sequence.current;
    try {
      const next = await api<Snapshot>("/resources");
      if (seq === sequence.current && key === libraryScope()) {
        set(next);
        fail("");
      }
    } catch (e) {
      if (seq === sequence.current) fail((e as Error).message);
    }
  }
  useEffect(() => {
    set(undefined);
    collect(false);
    void refresh();
    return () => {
      sequence.current++;
    };
  }, [key]);
  async function save(path: string, fields: object) {
    if (lock.current || key !== libraryScope()) throw Error("请稍后重试");
    lock.current = true;
    setBusy(true);
    try {
      const result = await write("/resources/" + path, {
        ...fields,
        library_epoch: key.split(".")[1],
      });
      await refresh();
      return result;
    } catch (e) {
      fail((e as Error).message);
      throw e;
    } finally {
      setBusy(false);
      lock.current = false;
    }
  }
  const star = useMemo(() => starIndex(data?.stars ?? []), [data]);
  const c = data && { data, busy, refresh, save, star };
  return (
    <section className="content-panel resources">
      <PageHead
        kicker=""
        title="剪藏与资料"
        action={
          <div className="resource-head-actions">
            <button className="text-button" disabled={busy} onClick={refresh}>
              刷新
            </button>
            {tab === "clips" && data?.enabled.clips && (
              <button className="primary" onClick={() => collect(true)}>
                <Icon name="plus" />
                新建剪藏
              </button>
            )}
          </div>
        }
      />
      <nav className="resource-tabs" aria-label="资料库">
        {Object.entries({
          clips: "剪藏",
          outcomes: "成果",
          views: "对象视图",
          favorites: "收藏与最近",
          files: "附件",
        })
          .filter(
            ([k]) =>
              !data || (k !== "clips" && k !== "views") || data.enabled[k],
          )
          .map(([k, v]) => (
            <Link
              key={k}
              aria-current={tab === k ? "page" : undefined}
              to={"/resources/" + k}
            >
              {v}
            </Link>
          ))}
      </nav>
      <ErrorMessage message={error} retry={refresh} />
      {c ? (
        (tab === "clips" || tab === "views") && !c.data.enabled[tab] ? (
          <p>
            此功能已关闭。<Link to="/settings/features">前往设置</Link>
          </p>
        ) : tab === "clips" ? (
          <>
            <Clippings c={c} id={id || clip || undefined} />
            {newClip && <Collect c={c} close={() => collect(false)} />}
          </>
        ) : tab === "outcomes" ? (
          <Deliveries c={c} id={id} />
        ) : tab === "views" ? (
          <Views key={(id || "") + search} c={c} id={id} />
        ) : tab === "favorites" ? (
          <Favorites c={c} />
        ) : (
          <Files data={c.data} />
        )
      ) : (
        !error && <p>正在读取资料…</p>
      )}
    </section>
  );
}
