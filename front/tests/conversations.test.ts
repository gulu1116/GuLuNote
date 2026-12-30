import { today } from "../src/data/types";
import { expect, it } from "vitest";
import { aiErrorMessage } from "../src/lib/ai-errors";
import {
  conversationGrouper,
  sameConversationProvider,
} from "../src/lib/conversations";
it("distinguishes invalid citations from malformed model responses", () => {
  expect(aiErrorMessage("INVALID_CITATION")).toContain("资料范围");
  expect(aiErrorMessage("PROVIDER_FORMAT")).toContain("JSON");
});
it("groups history by the library timezone including year boundaries", () => {
  const now = new Date("2026-12-31T16:30:00Z");
  const group = conversationGrouper("Asia/Shanghai", today("Asia/Shanghai", now));
  expect(group({ updated_at: "2026-12-31T16:10:00Z" })).toBe("今天");
  expect(group({ updated_at: "2026-12-31T15:59:00Z" })).toBe("昨天");
  expect(group({ updated_at: "2026-12-27T12:00:00Z" })).toBe("近七天");
  expect(group({ updated_at: "2026-12-25T16:00:00Z" })).toBe("近七天");
  expect(group({ updated_at: "2026-12-25T15:59:59Z" })).toBe("2026年12月");
  expect(group({ updated_at: "2026-11-01T12:00:00Z" })).toBe("2026年11月");
  const february = conversationGrouper("America/New_York", "2024-02-29");
  expect(february({ updated_at: "2024-02-02T00:00:00Z" })).toBe("本月更早");
});
it("does not reuse a session after an account or model configuration changes", () => {
  const binding = { providerId: "a", providerRevision: "2" };
  expect(sameConversationProvider(binding, { id: "a", revision: "2" })).toBe(
    true,
  );
  expect(sameConversationProvider(binding, { id: "b", revision: "2" })).toBe(
    false,
  );
  expect(sameConversationProvider(binding, { id: "a", revision: "3" })).toBe(
    false,
  );
  expect(sameConversationProvider(binding, undefined)).toBe(false);
});
