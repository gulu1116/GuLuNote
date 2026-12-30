import { authorization, checkScope, expected, receiptPath } from "../src/data/operations";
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
  expect(authorization(origin)).toEqual({
    library_id: "l",
    library_epoch: "e",
    authorization_version: "9",
  });
  expect(originalProof(origin)).toEqual(grant);
  expect(expected({ ...origin, revision: "11", content_hash: "keep-local" }))
    .toEqual({ ...grant, expected_revision: "11" });
  expect(() => originalProof()).toThrow();
});

it("requires the same authorization and active recovery support before a write", () => {
  const grant = { library_id: "l", library_epoch: "e", authorization_version: "9" };
  const boot = { ...grant, capabilities: { note_recovery_v1: true } };
  expect(() => checkScope(boot, grant)).not.toThrow();
  for (const change of [
    { library_id: "other" },
    { library_epoch: "f" },
    { authorization_version: "10" },
    { maintenance: { active: true } },
    { capabilities: {} },
  ])
    expect(() => checkScope({ ...boot, ...change }, grant)).toThrow("原读取已隔离");
  expect(() => checkScope(boot, { library_epoch: "e" })).toThrow("原读取已隔离");
  expect(receiptPath("op_1-2", "e")).toBe("/operations/op_1-2?library_epoch=e");
  expect(receiptPath("a?b", "x&y")).toBe("/operations/a%3Fb?library_epoch=x%26y");
});
