import { expect, it } from "vitest";
import { checksum, sha256 } from "../src/data/sha256";

it.each([
  ["", "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"],
  ["abc", "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"],
])("matches the SHA-256 vector for %j", async (text, expected) => {
  const blob = new Blob([text]);
  expect(Buffer.from(sha256(await blob.arrayBuffer())).toString("hex")).toBe(
    expected,
  );
  expect(await checksum(blob)).toBe(expected);
  expect(await checksum(await blob.arrayBuffer())).toBe(expected);
});

it("matches WebCrypto for unchanged Blob bytes and SHA-256 padding boundaries", async () => {
  const binary = Uint8Array.from({ length: 65537 }, (_, i) => i);
  const samples = [
    new Blob(["中文📝\r\n第二行\n\u0000e\u0301"]),
    new Blob([JSON.stringify(["inbox", null, "标题", "本机 B 📝\n第二行"])]),
    ...[1, 55, 56, 63, 64, 65, 119, 120, 127, 128, 65537].map(
      (size) => new Blob([binary.subarray(0, size)]),
    ),
  ];
  for (const sample of samples) {
    const bytes = await sample.arrayBuffer();
    const expected = await crypto.subtle.digest("SHA-256", bytes);
    expect(new Uint8Array(sha256(bytes))).toEqual(new Uint8Array(expected));
    expect(await checksum(sample)).toBe(Buffer.from(expected).toString("hex"));
    expect(await checksum(bytes)).toBe(Buffer.from(expected).toString("hex"));
  }
});
