import { expect, it } from "vitest";
import { pageNumbers, originalProof } from "../src/lib/scope-preview";
it("retains the selected page order and rejects ambiguous ranges", () => {
  expect(pageNumbers("4，1-2")).toEqual([4, 1, 2]);
  for (const input of ["", "1,", "1-6", "2-1", "0", "1,1", "1-3,3", "x", "1.2"])
    expect(() => pageNumbers(input)).toThrow();
});
it("passes only the captured grant for apply", () => {
  const grant = {
    library_id: "l",
    library_epoch: "e",
    authorization_version: "9",
    edit_token: "t",
  };
  const origin = { ...grant, id: "n", tree_revision: "7" };
  expect(originalProof(origin)).toEqual(grant);
  expect(() => originalProof()).toThrow();
});
