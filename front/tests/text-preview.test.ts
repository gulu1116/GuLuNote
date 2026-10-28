import { expect, it } from "vitest";
import { canPreviewText, decodeText } from "../src/lib/text-preview";
import { today } from "../src/data/types";

it("只读文本保留中文与 HTML 字面内容，按 BOM 识别 UTF-16", () => {
  const text = 'print("中文")\n<script>example</script>';
  expect(decodeText(new TextEncoder().encode(text))).toBe(text);
  expect(decodeText(Uint8Array.from([255, 254, 0x2d, 0x4e, 0x87, 0x65]))).toBe(
    "中文",
  );
  expect(canPreviewText("example.PY")).toBe(true);
  expect(canPreviewText("archive.zip")).toBe(false);
});

it("不把未知编码或二进制文件显示为乱码代码", () => {
  expect(() => decodeText(Uint8Array.from([0xff, 0x80]))).toThrow("编码");
  expect(() => decodeText(Uint8Array.from([65, 0, 66]))).toThrow("二进制");
});

it("今天按知识库时区计算，不受浏览器本地时区影响", () => {
  const instant = new Date("2026-10-23T00:30:00Z");
  expect(today("Asia/Shanghai", instant)).toBe("2026-10-23");
  expect(today("America/Los_Angeles", instant)).toBe("2026-10-22");
});
