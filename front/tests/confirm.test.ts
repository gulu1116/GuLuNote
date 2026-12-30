import { expect, it, vi } from "vitest";
import { ask, askText, confirmDanger, discard, registerConfirm } from "../src/lib/confirm";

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

it("危险操作沿用标题或指定按钮，放弃编辑保留返回入口", async () => {
  const host = vi.fn().mockResolvedValueOnce(true).mockResolvedValue(false);
  const release = registerConfirm(host);
  try {
    expect(await confirmDanger("删除草稿", "不可恢复")).toBe(true);
    expect(await confirmDanger("删除服务配置", "即将停止", "删除配置")).toBe(false);
    expect(await discard()).toBe(false);
    expect(host.mock.calls.map(([request]) => request)).toEqual([
      { title: "删除草稿", message: "不可恢复", confirm: "删除草稿", danger: true },
      { title: "删除服务配置", message: "即将停止", confirm: "删除配置", danger: true },
      {
        title: "放弃更改",
        message: "有尚未保存的更改，关闭后不会保留。",
        confirm: "放弃更改",
        cancel: "继续编辑",
        danger: true,
      },
    ]);
  } finally {
    release();
  }
});
