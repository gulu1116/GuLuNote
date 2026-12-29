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

it("keeps separate target copies for an image nested in an attachment link", async () => {
  const image = "11111111-1111-4111-8111-111111111111";
  const link = "22222222-2222-4222-8222-222222222222";
  const copiedImage = "33333333-3333-4333-8333-333333333333";
  const copiedLink = "44444444-4444-4444-8444-444444444444";
  const copy = vi.fn(async (id: string) =>
    id === image ? copiedImage : copiedLink,
  );
  const text = `[![缩略图](asset:${image})](<asset:${link}> "原件") [再看](asset:${link})`;
  const result = await copyPastedAssets(text, copy);
  expect(copy.mock.calls).toEqual([[link], [image]]);
  expect(result).toBe(
    `[![缩略图](asset:${copiedImage})](<asset:${copiedLink}> "原件") [再看](asset:${copiedLink})`,
  );
});

it("never rewrites an example in the label or title as a paste destination", async () => {
  const old = "11111111-1111-4111-8111-111111111111";
  const next = "22222222-2222-4222-8222-222222222222";
  const example = `[示例](asset:${old})`;
  const result = await copyPastedAssets(
    `[\`${example}\`](asset:${old} "${example}")`,
    async () => next,
  );
  expect(result).toBe(`[\`${example}\`](asset:${next} "${example}")`);
});

it("copies table links and angle-bracket definitions without changing line endings or titles", async () => {
  const id = "11111111-1111-4111-8111-111111111111";
  const next = "22222222-2222-4222-8222-222222222222";
  const markup = (dest: string) =>
    [
      "|附件|",
      "|- |",
      `|[文档](<asset:${dest}> "asset:${id}")|`,
      "",
      "[图片][x]",
      "",
      "[x]:",
      `  <asset:${dest}> 'asset:${id}'`,
    ].join("\r\n");
  const copy = vi.fn(async () => next);
  expect(await copyPastedAssets(markup(id), copy)).toBe(markup(next));
  expect(copy.mock.calls).toHaveLength(1);
});

it.each(["<asset:", "[例](asset&#58;"])(
  "rejects ambiguous paste syntax %s before copying the first valid attachment",
  async (start) => {
    const id = "11111111-1111-4111-8111-111111111111";
    const text = `[文档](asset:${id}) ${start}${id}${start.startsWith("<") ? ">" : ")"}`;
    const copy = vi.fn(async () => "copy");
    await expect(copyPastedAssets(text, copy)).rejects.toThrow(
      "无法安全识别图片引用",
    );
    expect(copy).not.toHaveBeenCalled();
  },
);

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
