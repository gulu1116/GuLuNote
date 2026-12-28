import { expect, it } from "vitest";
import { aiErrorMessage } from "../src/lib/ai-errors";
import {
  conversationGroup,
  sameConversationProvider,
} from "../src/lib/conversations";
it("distinguishes invalid citations from malformed model responses", () => {
  expect(aiErrorMessage("INVALID_CITATION")).toContain("资料范围");
  expect(aiErrorMessage("PROVIDER_FORMAT")).toContain("JSON");
});
it("groups history by the library timezone including year boundaries", () => {
  const now = new Date("2026-12-31T16:30:00Z");
  expect(conversationGroup("2026-12-31T16:10:00Z", "Asia/Shanghai", now)).toBe(
    "今天",
  );
  expect(conversationGroup("2026-12-31T15:59:00Z", "Asia/Shanghai", now)).toBe(
    "昨天",
  );
  expect(conversationGroup("2026-12-27T12:00:00Z", "Asia/Shanghai", now)).toBe(
    "近七天",
  );
  expect(conversationGroup("2026-11-01T12:00:00Z", "Asia/Shanghai", now)).toBe(
    "2026年11月",
  );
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
