import { expect, it } from "vitest";
import { checksum } from "../src/data/sha256";
import {
  anchor,
  prepareAnchor,
  marker,
  placeholders,
  replaceAnchor,
  describeFile,
  uploadStatusPath,
} from "../src/data/upload-anchor";
it("anchors same-name files in source order despite failures and late completion", async () => {
  const slots = [0, 1, 2].map((i) =>
    anchor(
      new File([String(i)], "same.jpg", { type: "image/jpeg" }),
      "old",
      "n",
      "writer",
      i,
    ),
  );
  let body = slots.map((s) => marker(s.id)).join(" ");
  expect(await checksum(slots[0].blob)).not.toEqual(
    await checksum(slots[1].blob),
  );
  for (const i of [2, 0])
    body = replaceAnchor(body, slots[i], "n", "old", "a" + i);
  expect(placeholders(body)).toEqual([slots[1].id]);
  expect(() => replaceAnchor(body, slots[1], "n", "new", "id")).toThrow();
  expect(() => replaceAnchor(body, slots[1], "other", "old", "id")).toThrow();
  expect(() =>
    replaceAnchor(body + body, slots[1], "n", "old", "id"),
  ).toThrow();
  expect(() => replaceAnchor(body, slots[0], "n", "old", "id")).toThrow();
  expect(replaceAnchor(body, slots[1], "n", "old", null)).toBe(
    "![same.jpg](asset:a0)  ![same.jpg](asset:a2)",
  );
  expect(replaceAnchor(body, slots[1], "n", "old", "a1")).toBe(
    "![same.jpg](asset:a0) ![same.jpg](asset:a1) ![same.jpg](asset:a2)",
  );
});

it("validates a single anchor without modifying the surrounding text", () => {
  const slot = anchor(new File(["x"], "文[$&]档.txt"), "e", "n", "w", 0);
  const text = marker(slot.id);
  const before = "前🌙\r\n", after = "\r后" + marker("b".repeat(36));
  const body = before + text + after;
  expect(prepareAnchor(body, slot, "n", "e")).toEqual({
    from: before.length, to: before.length + text.length, label: "[文$&档.txt]",
  });
  expect(replaceAnchor(body, slot, "n", "e", "asset")).toBe(
    before + "[文$&档.txt](asset:asset)" + after,
  );
  expect(replaceAnchor(body, slot, "n", "e", null)).toBe(before + after);
  for (const field of ["mime", "name"]) {
    const damaged = { ...slot, [field]: undefined };
    expect(() => prepareAnchor(body, damaged, "n", "e")).toThrow(TypeError);
  }
  for (const invalid of [before, text + text, body + text])
    expect(() => prepareAnchor(invalid, slot, "n", "e")).toThrow("上传位置已改变");
  expect(() => prepareAnchor(text, slot, "n", "other")).toThrow("上传位置已改变");
  expect(() => prepareAnchor(text, slot, "other", "e")).toThrow("上传位置已改变");
});

it("uses only the intended library and owner in each upload status query", () => {
  const scope = { library_id: "L", library_epoch: "E", edit_token: "private" };
  expect(uploadStatusPath("/uploads/u", scope, { note_id: "n +" })).toBe(
    "/uploads/u?library_id=L&library_epoch=E&note_id=n+%2B",
  );
  expect(uploadStatusPath("/uploads/u", scope, { capture_id: "c&1" })).toBe(
    "/uploads/u?library_id=L&library_epoch=E&capture_id=c%261",
  );
  expect(describeFile(new File(["ab"], "x"))).toEqual({
    file_name: "x", category: "attachment", declared_mime: "application/octet-stream", expected_bytes: 2,
  });
  expect(describeFile(new File(["图"], "a.png", { type: "image/png" }))).toEqual({
    file_name: "a.png", category: "image", declared_mime: "image/png", expected_bytes: 3,
  });
});
