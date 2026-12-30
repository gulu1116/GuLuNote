export type LibraryScope = { library_id: string; library_epoch: string };
export type Authorization = LibraryScope & { authorization_version: string };
export type EditGrant = Authorization & { edit_token: string };
export type Proof = EditGrant & {
  id: string;
  revision: string;
  content_hash?: string;
};

// Canonical unsigned decimal strings of the same length sort numerically.
export function validCounter(value: unknown): value is string {
  return (
    typeof value === "string" &&
    /^(0|[1-9][0-9]{0,19})$/.test(value) &&
    (value.length < 20 || value <= "18446744073709551615")
  );
}

// Older queued writes can carry only the epoch. Keep their missing fields distinct.
type SavedAuthorization = Partial<Authorization> & { library_epoch: string };

export const scopeKey = ({ library_id, library_epoch }: LibraryScope) =>
  library_id + "." + library_epoch;

export const sameScope = (a?: LibraryScope, b?: SavedAuthorization) =>
  a?.library_epoch === b?.library_epoch && a?.library_id === b?.library_id;

export const sameAuthorization = (a: Authorization, b: SavedAuthorization) =>
  sameScope(a, b) && a.authorization_version === b.authorization_version;

export function authorization({
  library_id,
  library_epoch,
  authorization_version,
}: Authorization) {
  return { library_id, library_epoch, authorization_version };
}

export function editGrant(origin: EditGrant) {
  return { ...authorization(origin), edit_token: origin.edit_token };
}

export function expected(row: Proof) {
  return {
    ...authorization(row),
    expected_revision: row.revision,
    edit_token: row.edit_token,
  };
}

export function checkScope(boot: any, origin?: SavedAuthorization) {
  if (
    !origin ||
    !sameAuthorization(boot, origin) ||
    !boot.capabilities?.note_recovery_v1 ||
    boot.maintenance?.active
  )
    throw Error("原读取已隔离，请下载草稿或重新打开核对");
}

export const receiptPath = (operation: string, epoch: string) =>
  "/operations/" +
  encodeURIComponent(operation) +
  "?library_epoch=" +
  encodeURIComponent(epoch);
