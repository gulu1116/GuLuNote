import { expect, it } from "vitest";
import {
  anchor,
  marker,
  placeholders,
  replaceAnchor,
  checksum,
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
