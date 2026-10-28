import { expect, it, vi } from "vitest";
import { copyPastedAssets } from "../src/lib/asset-copy";

it("copies real image and reference destinations once while preserving literal code", async () => {
  const old = "11111111-1111-4111-8111-111111111111",
    next = "22222222-2222-4222-8222-222222222222";
  const text = `![图片](asset:${old})\r\n\r\n[附件][a]\r\n\r\n[a]: asset:${old} "标题"\r\n\r\n\`![示例](asset:${old})\`\r\n\r\n\`\`\`md\r\n![示例](asset:${old})\r\n\`\`\`\r\n`;
  const copy = vi.fn(async () => next);
  const result = await copyPastedAssets(text, copy);
  expect(copy).toHaveBeenCalledTimes(1);
  expect(result).toContain(`![图片](asset:${next})\r\n`);
  expect(result).toContain(`[a]: asset:${next} "标题"`);
  expect(result.match(new RegExp(old, "g"))).toHaveLength(2);
});

it("does not insert a foreign reference when copying fails", async () => {
  await expect(
    copyPastedAssets(
      "![图](asset:11111111-1111-4111-8111-111111111111)",
      async () => {
        throw Error("离线");
      },
    ),
  ).rejects.toThrow("离线");
});
