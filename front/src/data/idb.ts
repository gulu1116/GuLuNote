import type { IDBPDatabase, IDBPTransaction } from "idb";

// 单个请求失败会同时拒绝请求和 tx.done。先接住后者，避免调用方处理请求错误后
// 又收到未处理的拒绝。仍返回原始事务，成功写入必须等待 tx.done 确认提交。
export function startWrite<Stores extends string[]>(db: IDBPDatabase, ...stores: Stores) {
  const tx = db.transaction(stores, "readwrite");
  void tx.done.catch(() => {});
  return tx;
}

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
