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

it("matches the library date across DST, timezone changes, and invalid timestamps", () => {
  for (const zone of [
    "America/New_York",
    "Asia/Kathmandu",
    "Pacific/Auckland",
    "America/New_York",
  ]) {
    for (const instant of [
      "2026-03-08T06:59:59Z",
      "2026-03-08T07:00:00Z",
      "bad",
      "2026-11-01T05:59:59Z",
    ]) {
      const at = new Date(instant);
      expect(today(zone, at)).toBe(
        at.toLocaleDateString("sv-SE", { timeZone: zone }),
      );
    }
  }
  expect(() => today("unknown/timezone")).toThrow(RangeError);
  expect(today("America/New_York", new Date("2026-11-01T03:59:59Z"))).toBe(
    "2026-10-31",
  );
});

it("今天按知识库时区计算，不受浏览器本地时区影响", () => {
  const instant = new Date("2026-10-23T00:30:00Z");
  expect(today("Asia/Shanghai", instant)).toBe("2026-10-23");
  expect(today("America/Los_Angeles", instant)).toBe("2026-10-22");
});
