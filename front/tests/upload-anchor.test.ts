import { expect, it } from "vitest";
import {
  anchor,
  marker,
  placeholders,
  replaceAnchor,
  checksum,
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
