import { Link } from "react-router-dom";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { uid, sectionNames } from "../data/types";
import { folderPath } from "../lib/domain";
import {
  api,
  connect,
  getLibraryEpoch,
  getAuthorizationVersion,
  write,
  rootOptions,
  recoveryGroup,
  libraryScope,
  recoveryScope,
  type RecoveryGroup,
} from "../data/server";
import { local } from "../data/note-cache";
import { useLibrary } from "../data/context";
import { ErrorMessage, Modal, PageHead } from "../components/Primitives";

type Item = {
  id: string;
  kind: "note" | "folder";
  title: string;
  revision: string;
  trashed_at: string;
  library_epoch: string;
  library_id: string;
};
type Preview = {
  item: Item;
  preview_token: string;
  notes: number;
  folders: number;
};

export function Trash() {
  const { reload } = useLibrary();
  const [retention, setRetention] = useState({ value: 0, revision: "0" });
  const [recover, setRecover] = useState<{
    group: RecoveryGroup;
    scope: string;
  } | null>(null);
  const [unresolved, setUnresolved] = useState<StoredRestore[]>([]);
  const [receiptNotice, setReceiptNotice] = useState("");
  const live = useRef(false);
  useLayoutEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);
  const [query, setQuery] = useState("");
  const [items, setItems] = useState<Item[]>([]);
  const [error, setError] = useState("");
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<Preview | null>(null);
  const load = async () => {
    const [trash, settings] = await Promise.all([
      api<{ items: Item[] }>("/trash"),
      api("/settings"),
    ]);
    setItems(trash.items);
    // 丢回包后根组可能已不在列表。仍可按原号查询，不显示旧名称。
    setUnresolved(await unlistedRestores(trash.items));
    const setting = settings.trash_retention_days || {
      value: 0,
      revision: "0",
    };
    setRetention(setting);
    setLoaded(true);
  };
  useEffect(() => {
    void load().catch((e) => setError(e.message));
  }, []);
  const closeRestore = () => {
    setRecover(null);
    void load().catch((e) => setError(e.message));
  };
  const checkLegacy = async (entry: StoredRestore) => {
    setBusy(true);
    setReceiptNotice("");
    try {
      await checkStoredRestore(entry, () => live.current);
      if (live.current) {
        setUnresolved((rows) => rows.filter((r) => r !== entry));
        setReceiptNotice("已核对到恢复回执。");
      }
    } catch {
      if (live.current) setReceiptNotice("恢复结果待核对，未重新提交。");
    } finally {
      if (live.current) setBusy(false);
    }
  };
  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError("");
    try {
      await fn();
      await reload();
      await load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="content-panel">
      <PageHead
        title="回收站"
        kicker=""
        description="笔记、附件和历史暂时保留。恢复后回到原目录；永久删除无法撤销。"
      />
      <ErrorMessage
        message={error}
        retry={() => void load().catch((e) => setError(e.message))}
      />
      {loaded && <Link to="/settings/editor">查看和修改回收站保留期限</Link>}
      {retention.value > 0 && (
        <p className="inline-note">
          已启用自动清理：超过 {retention.value}{" "}
          天的回收资料会永久删除。含有较新回收内容的文件夹会继续保留。
        </p>
      )}
      {!loaded && <p role="status">正在读取回收站…</p>}
      {receiptNotice && <p role="status">{receiptNotice}</p>}
      {unresolved.map((entry) => (
        <button
          key={JSON.stringify(entry.key)}
          className="secondary"
          disabled={busy || !!recover}
          onClick={() =>
            entry.pending.kind
              ? setRecover({
                  group: {
                    kind: entry.pending.kind,
                    id: entry.pending.groupId,
                  },
                  scope: entry.scope,
                })
              : void checkLegacy(entry)
          }
        >
          核对恢复回执
        </button>
      ))}
      {loaded && !items.length && <p>回收站为空。</p>}
      <input
        className="form-input"
        placeholder="搜索回收站"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
      />
      {items
        .filter((item) =>
          item.title.toLowerCase().includes(query.toLowerCase()),
        )
        .map((item) => (
          <article className="file-row" key={item.id}>
            <div>
              <h3>{item.title}</h3>
              <p>
                {item.kind === "folder" ? "文件夹及其中资料" : "笔记"} ·{" "}
                {new Date(item.trashed_at).toLocaleString("zh-CN")}
              </p>
            </div>
            <div className="action-row">
              <button
                className="secondary"
                disabled={busy || !!recover}
                onClick={() => {
                  if (
                    item.library_id + "." + item.library_epoch !==
                    libraryScope()
                  ) {
                    setError("知识库已变化，请重新读取回收站");
                    return;
                  }
                  setError("");
                  setRecover({
                    group: { kind: item.kind, id: item.id },
                    scope: recoveryScope(),
                  });
                }}
              >
                恢复
              </button>
              <button
                className="text-button danger"
                disabled={busy}
                onClick={() =>
                  void act(async () => {
                    const data = await write("/trash/previews", {
                      library_id: item.library_id,
                      library_epoch: item.library_epoch,
                      target_type: item.kind,
                      target_id: item.id,
                    });
                    setPreview({ ...data, item });
                  })
                }
              >
                永久删除…
              </button>
            </div>
          </article>
        ))}
      {recover && (
        <RecoverNote
          noteId={null}
          group={recover.group}
          scope={recover.scope}
          close={closeRestore}
          recheck={closeRestore}
        />
      )}
      {preview && (
        <Modal title="永久删除资料" onClose={() => setPreview(null)}>
          <p>
            将永久删除“{preview.item.title}”，包含 {preview.folders} 个文件夹、
            {preview.notes} 篇笔记及其附件和历史。此操作无法恢复。
          </p>
          <button
            className="danger-button"
            disabled={busy}
            onClick={() =>
              void act(async () => {
                await write("/deletions", {
                  preview_token: preview.preview_token,
                });
                setPreview(null);
              })
            }
          >
            确认永久删除
          </button>
        </Modal>
      )}
    </section>
  );
}

type Restore = (
  submit: (path: string, body: object) => Promise<any>,
) => Promise<void>;

function RestoreDialog({
  recover,
  reconfirm = false,
  busy,
  error,
  onClose,
  onConfirm,
}: {
  recover: Item;
  reconfirm?: boolean;
  busy: boolean;
  error: string;
  onClose: () => void;
  onConfirm: (restore: Restore) => void;
}) {
  const { data } = useLibrary();
  const [destination, setDestination] = useState(""),
    [name, setName] = useState("");
  const restore: Restore = async (submit) => {
    const result = await submit(
      "/trash/" + recover.kind + "/" + recover.id + "/restore",
      {
        library_id: recover.library_id,
        library_epoch: recover.library_epoch,
        expected_revision: recover.revision,
        target_folder_id: destination || undefined,
        new_name: name.trim() || undefined,
      },
    );
    if (!result?.restored || result.id !== recover.id)
      throw Error("请重新核对恢复结果");
  };
  return (
    <Modal title={"恢复 " + recover.title} onClose={onClose}>
      <p>如原目录也在回收站，可先恢复父目录，或在下方另选位置。</p>
      {reconfirm && (
        <p role="alert">
          上次恢复请求已被拒绝。已重新核对回收对象，请检查恢复选项后重新确认。
        </p>
      )}
      <ErrorMessage message={error} />
      <select
        className="form-input"
        disabled={busy}
        aria-label="恢复位置"
        value={destination}
        onChange={(e) => setDestination(e.target.value)}
      >
        <option value="">原位置</option>
        {rootOptions().map((r) => (
          <option key={r.id} value={r.id}>
            {sectionNames[r.code]}
          </option>
        ))}
        {data!.folders.map((f) => (
          <option key={f.id} value={f.id}>
            {folderPath(data!.folders, f.id, f.section)}
          </option>
        ))}
      </select>
      {recover.kind === "folder" && (
        <input
          className="form-input"
          disabled={busy}
          placeholder="遇到同名目录时输入新名称"
          maxLength={255}
          value={name}
          onChange={(e) => setName(e.target.value)}
        />
      )}
      <button
        disabled={busy}
        className="primary"
        onClick={() => onConfirm(restore)}
      >
        {reconfirm ? "重新确认恢复" : "确认恢复"}
      </button>
      {reconfirm && (
        <button className="secondary" disabled={busy} onClick={onClose}>
          取消恢复
        </button>
      )}
    </Modal>
  );
}

type ReviewedRestore = Item & {
  noteId: string | null;
  authorizationVersion: string;
};

type PendingRestore = {
  operation: string;
  groupId: string;
  kind?: RecoveryGroup["kind"];
};
function restoreRange(library: string) {
  const prefix = ["restore-from-link", library];
  return IDBKeyRange.bound(prefix, [...prefix, []], false, true);
}
class RestoreUnknown extends Error {}

type StoredRestore = {
  key: IDBValidKey;
  pending: PendingRestore;
  scope: string;
};

// 早期旧链接只在成员键下存原号与组 ID。离表后也能查号，不推断组类型。
export async function unlistedRestores(items: Item[]) {
  const scope = recoveryScope(),
    library = libraryScope();
  const rows: StoredRestore[] = [];
  let cursor = await (await local)
    .transaction("state")
    .store.openCursor(restoreRange(library));
  while (cursor) {
    const { key, value: pending } = cursor;
    if (
      Array.isArray(key) &&
      key.length === 3 &&
      key[1] === library &&
      typeof key[2] === "string" &&
      (pending?.kind === "note" ||
        pending?.kind === "folder" ||
        (pending?.kind === undefined && /^[a-zA-Z0-9_-]+$/.test(key[2]))) &&
      typeof pending?.operation === "string" &&
      /^[a-zA-Z0-9_-]+$/.test(pending.operation) &&
      typeof pending.groupId === "string" &&
      /^[a-zA-Z0-9_-]+$/.test(pending.groupId) &&
      !items.some(
        (r) =>
          r.id === pending.groupId &&
          (!pending.kind || r.kind === pending.kind),
      )
    )
      rows.push({ key, pending, scope });
    cursor = await cursor.continue();
  }
  return rows;
}

async function restoreReceipt(pending: PendingRestore, valid: () => void) {
  valid();
  const r = await api(
    "/operations/" +
      encodeURIComponent(pending.operation) +
      "?library_epoch=" +
      encodeURIComponent(getLibraryEpoch()),
    { cache: "no-store" },
    false,
  );
  valid();
  if (r.state === "unknown") return false;
  if (
    r.state !== "committed" ||
    (r.status !== undefined && r.status !== 200) ||
    r.result?.restored !== true ||
    r.result.id !== pending.groupId
  )
    throw Error();
  return r.result;
}

function matchesRestore(
  value: PendingRestore | undefined,
  pending: PendingRestore,
) {
  return (
    value?.operation === pending.operation &&
    value.groupId === pending.groupId &&
    value.kind === pending.kind
  );
}

async function clearRestore(
  key: IDBValidKey,
  pending: PendingRestore,
  valid?: () => void,
) {
  const tx = (await local).transaction("state", "readwrite");
  const value = await tx.store.get(key);
  valid?.();
  if (matchesRestore(value, pending)) await tx.store.delete(key);
  else if (valid) throw new RestoreUnknown();
  await tx.done;
}

export async function checkStoredRestore(
  { key, pending, scope }: StoredRestore,
  current: () => boolean,
) {
  const valid = () => {
    if (
      !current() ||
      scope !== recoveryScope() ||
      !Array.isArray(key) ||
      key.length !== 3 ||
      key[0] !== "restore-from-link" ||
      key[1] !== libraryScope()
    )
      throw new RestoreUnknown();
  };
  try {
    valid();
    await connect();
    valid();
    if (!matchesRestore(await (await local).get("state", key), pending))
      throw new RestoreUnknown();
    if (!(await restoreReceipt(pending, valid))) throw new RestoreUnknown();
    await clearRestore(key, pending, valid);
  } catch {
    throw new RestoreUnknown();
  }
}

// 两入口共用恢复确认。普通回收站只核可见根组，旧链接还须核原笔记成员。
export async function restoreFromLink(
  noteId: string | null,
  scope: string,
  group: RecoveryGroup,
  current: () => boolean,
  item: ReviewedRestore | null,
  restore?: Restore,
) {
  const db = await local;
  const library = libraryScope();
  const key = [
    "restore-from-link",
    library,
    noteId ?? "root:" + group.kind + ":" + group.id,
  ];
  // 查重和占用在同一事务完成。兼容此前按成员 ID 保留的未决号。
  async function reserve(next?: PendingRestore) {
    const tx = db.transaction("state", "readwrite");
    let cursor = await tx.store.openCursor(restoreRange(library));
    while (cursor) {
      const pending: PendingRestore = cursor.value;
      if (
        (cursor.key as string[])[2] === key[2] ||
        (pending.groupId === group.id &&
          (!pending.kind || pending.kind === group.kind))
      )
        return { key: cursor.key, pending };
      cursor = await cursor.continue();
    }
    if (next) await tx.store.add(next, key);
    await tx.done;
  }
  const valid = () => {
    if (!current() || scope !== recoveryScope())
      throw Error("请重新核对原链接");
  };
  const read = async () => {
    valid();
    const authorizationVersion = getAuthorizationVersion();
    if (
      typeof authorizationVersion !== "string" ||
      !/^(0|[1-9][0-9]{0,19})$/.test(authorizationVersion) ||
      BigInt(authorizationVersion) > 18446744073709551615n
    ) {
      await connect();
      throw Error("请重新核对恢复权限");
    }
    if (noteId !== null) {
      const checked = await recoveryGroup(noteId, scope);
      valid();
      if (checked?.kind !== group.kind || checked.id !== group.id)
        throw Error();
    }
    const result = await api<{ items: Item[] }>(
      "/trash",
      { cache: "no-store" },
      false,
    );
    valid();
    const row = result.items.find(
      (r) =>
        r.kind === group.kind &&
        r.id === group.id &&
        r.library_id + "." + r.library_epoch === libraryScope() &&
        /^[1-9]\d*$/.test(r.revision),
    );
    if (
      !row ||
      (item &&
        (item.noteId !== noteId ||
          item.id !== row.id ||
          item.kind !== row.kind ||
          item.library_id !== row.library_id ||
          item.library_epoch !== row.library_epoch ||
          item.revision !== row.revision ||
          item.authorizationVersion !== authorizationVersion))
    )
      throw Error();
    return { ...row, noteId, authorizationVersion };
  };
  valid();
  const previous = await reserve();
  if (previous) {
    await checkStoredRestore({ ...previous, scope }, current);
    return null;
  }
  const row = await read();
  if (!restore) return row;
  if (!item) throw Error();
  const pending = { operation: uid(), groupId: group.id, kind: group.kind };
  if (await reserve(pending)) throw new RestoreUnknown();
  let unknown = false;
  try {
    await restore(async (path, input) => {
      const options = {
        method: "POST",
        // 锁内按打开确认框时的授权复核首次写。续期不能替旧确认补签。
        body: JSON.stringify({
          ...input,
          operation_id: pending.operation,
          authorization_version: item.authorizationVersion,
        }),
      };
      valid();
      unknown = true;
      return api(path, options, false);
    });
    unknown = false;
    return null;
  } catch (e) {
    if (!unknown) throw e;
    const { status, code } = e as { status?: number; code?: string };
    if (status && status >= 400 && status < 500 && status !== 408) {
      unknown = false;
      if (status === 403 && code === "AUTHORIZATION_CHANGED") {
        valid();
        await connect();
        throw e;
      }
      if (status !== 403 || code !== "CSRF_FAILED") throw e;
    }
    // 原号只查回执。签名过期与缺少 CSRF 头同码，续期同范围也不能沿用旧确认。
    try {
      valid();
      await connect();
      if (await restoreReceipt(pending, valid)) {
        unknown = false;
        return null;
      }
    } catch (failure) {
      if (unknown) throw new RestoreUnknown();
      throw failure;
    }
    if (unknown) throw new RestoreUnknown();
    // 只有首次请求在进入写事务前明确被拒绝，才重新读取并交给用户选择。
    return await read();
  } finally {
    if (!unknown) await clearRestore(key, pending);
  }
}

// 在原链接上复用回收站的确认框，取消与恢复均不向历史栈插入中间页。
export function RecoverNote({
  noteId,
  scope,
  group,
  recheck,
  close,
}: {
  noteId: string | null;
  close?: () => void;
  scope: string;
  group: RecoveryGroup;
  recheck: () => void;
}) {
  const { reload } = useLibrary();
  const [item, setItem] = useState<ReviewedRestore | null>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const live = useRef(false);
  useLayoutEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);
  const current = () => live.current && scope === recoveryScope();
  const [pending, setPending] = useState(false);
  const [reconfirm, setReconfirm] = useState(false);
  async function review(restore?: Restore) {
    setBusy(true);
    try {
      const row = await restoreFromLink(
        noteId,
        scope,
        group,
        current,
        item,
        restore,
      );
      if (!current()) return;
      setItem(row);
      setReconfirm(!!row && !!restore);
      setPending(false);
      if (!row) {
        await reload();
        if (current()) recheck();
      }
    } catch (e) {
      if (live.current) {
        setItem(null);
        if (e instanceof RestoreUnknown) setPending(true);
        else setFailed(true);
      }
    } finally {
      if (live.current) setBusy(false);
    }
  }
  const fromTrash = noteId === null;
  useEffect(() => {
    if (fromTrash) void review();
  }, []);
  const dismiss = () => {
    if (busy) return;
    setItem(null);
    close?.();
  };
  const feedback =
    failed || scope !== recoveryScope() ? (
      <p role="alert">
        {fromTrash
          ? "恢复对象或权限已变化，请重新读取回收站。"
          : "暂时无法读取原笔记。请重新核对后再选择恢复对象。"}
      </p>
    ) : pending ? (
      <div>
        <p role="status">恢复结果待核对，未重新提交。</p>
        <button
          className="secondary"
          autoFocus
          disabled={busy}
          onClick={() => void review()}
        >
          核对恢复回执
        </button>
      </div>
    ) : null;
  if (feedback)
    return fromTrash ? (
      <Modal title="核对恢复" onClose={dismiss}>
        {feedback}
      </Modal>
    ) : (
      feedback
    );
  return (
    <>
      {fromTrash ? (
        !item && <p role="status">正在核对恢复对象…</p>
      ) : (
        <>
          <p>
            {group.kind === "folder"
              ? "这篇笔记随文件夹移入了回收站，恢复将包含同组资料。"
              : "这篇笔记在回收站中。"}
          </p>
          <button
            className="primary"
            disabled={busy}
            onClick={() => void review()}
          >
            {group.kind === "folder" ? "恢复所在文件夹…" : "恢复原笔记…"}
          </button>
        </>
      )}
      {item && (
        <RestoreDialog
          recover={item}
          reconfirm={reconfirm}
          busy={busy}
          error=""
          onClose={dismiss}
          onConfirm={(restore) => void review(restore)}
        />
      )}
    </>
  );
}
