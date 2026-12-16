import { expect, it } from "vitest";
import { taskUndoFeedback } from "../src/components/taskUndoFeedback";

const ready = () => true;
const onlyV = (id: string) => id === "V";

it("keeps V available after T conflicts first, but counts no retry when V conflicts last", () => {
  const first = taskUndoFeedback(["V"], [], ready, 1, {
    succeeded: 0,
    checked: false,
  });
  expect(first.status).toContain(
    "本次撤销成功 0 项。需重读重选 1 项，待查原号 0 项，仍可撤销 1 项。",
  );
  expect(first.button).toBe("撤销解除 1 项");
  const last = taskUndoFeedback([], [], ready, 1, {
    succeeded: 1,
    checked: false,
  });
  expect(last.status).toContain(
    "本次撤销成功 1 项。需重读重选 1 项，待查原号 0 项，仍可撤销 0 项。",
  );
});

it("checks T first even if stale, then counts its success separately from V", () => {
  const pending = taskUndoFeedback(["T", "V"], ["T"], onlyV, 0, {
    succeeded: 0,
    checked: false,
  });
  expect(pending.status).toContain(
    "需重读重选 0 项，待查原号 1 项，仍可撤销 1 项",
  );
  expect(pending.button).toBe("核对撤销 1 项");
  const checked = taskUndoFeedback(["V"], [], onlyV, 0, {
    succeeded: 1,
    checked: true,
  });
  expect(checked.status).toBe(
    "本次撤销成功 1 项（已按原号核对）。需重读重选 0 项，待查原号 0 项，仍可撤销 1 项。",
  );
  expect(checked.button).toBe("撤销解除 1 项");
});

it("counts a locally blocked batch separately from a server rejection", () => {
  const blocked = taskUndoFeedback(["T", "V"], [], onlyV, 0);
  expect(blocked.status).toContain(
    "需重读重选 1 项，待查原号 0 项，仍可撤销 0 项",
  );
  expect(blocked.status).toContain("另有 1 项需从「全部」重选后确认");
  expect(blocked.button).toBe("撤销已暂停");
  expect(taskUndoFeedback(["T", "V"], [], ready, 0)).toEqual({
    status: "",
    button: "撤销解除 2 项",
  });
});
