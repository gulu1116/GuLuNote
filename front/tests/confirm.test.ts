import { expect, it, vi } from "vitest";
import { ask, askText, registerConfirm } from "../src/lib/confirm";

it("可选说明区分取消、留空、填写内容，输入结果不能误作操作确认", async () => {
  const host = vi
    .fn()
    .mockResolvedValueOnce(false)
    .mockResolvedValueOnce("")
    .mockResolvedValueOnce("  回访  ")
    .mockResolvedValueOnce("true");
  const release = registerConfirm(host);
  try {
    const request = {
      title: "取消项目",
      message: "可以填写原因。",
      input: { label: "原因", maxLength: 128, optional: true },
      confirm: "取消项目",
    };
    expect(await askText(request)).toBeNull();
    expect(await askText(request)).toBe("");
    expect(await askText(request)).toBe("回访");
    expect(await ask(request)).toBe(false);
  } finally {
    release();
  }
});
