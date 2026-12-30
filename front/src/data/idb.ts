import type { IDBPDatabase, IDBPTransaction } from "idb";

// 请求间的同步异常不会自动撤销已提交给 IndexedDB 的写入。
export async function atomicWrite<T>(
  db: IDBPDatabase,
  stores: string[],
  change: (tx: IDBPTransaction<unknown, string[], "readwrite">) => Promise<T>,
) {
  const tx = db.transaction(stores, "readwrite");
  try {
    const result = await change(tx);
    await tx.done;
    return result;
  } catch (error) {
    try {
      tx.abort();
    } catch {
      // IndexedDB 可能已因请求失败自行中止。
    }
    await tx.done.catch(() => {});
    throw error;
  }
}
