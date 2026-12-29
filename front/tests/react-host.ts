import { createRoot } from "react-dom/client";
import { vi } from "vitest";

// Tests that render hook owners returning null need only a DOM event target.
export function componentHost() {
  const eventWindow = Object.assign(new EventTarget(), {
    HTMLIFrameElement: class {},
  });
  const document = Object.assign(new EventTarget(), {
    nodeType: 9,
    defaultView: eventWindow,
    activeElement: null,
    body: null,
  });
  const host = Object.assign(new EventTarget(), {
    nodeType: 1,
    tagName: "DIV",
    nodeName: "DIV",
    ownerDocument: document,
    namespaceURI: "http://www.w3.org/1999/xhtml",
    textContent: "",
  });
  return { eventWindow, document, host };
}

export function testRoot(doc: object = { body: {} }, win: object = {}) {
  const { eventWindow, document, host } = componentHost();
  vi.stubGlobal("window", Object.assign(eventWindow, win));
  vi.stubGlobal("document", Object.assign(document, doc));
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  return createRoot(host as unknown as HTMLElement);
}
