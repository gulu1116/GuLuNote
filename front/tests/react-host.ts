import { Children, isValidElement, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { vi } from "vitest";

// Tests that render hook owners returning null need only a DOM event target.
export function componentHost(doc: object = {}, win: object = {}) {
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
  vi.stubGlobal("window", Object.assign(eventWindow, win));
  vi.stubGlobal("document", Object.assign(document, doc));
  const root = createRoot(host as unknown as HTMLElement);
  return { eventWindow, host, root };
}

export function testRoot(doc: object = { body: {} }, win?: object) {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  return componentHost(doc, win).root;
}

export function pageRoot(doc?: object) {
  vi.stubGlobal("location", { search: "" });
  return testRoot(doc, {
    matchMedia: () => Object.assign(new EventTarget(), { matches: false }),
  });
}

export function walk(node: ReactNode): any[] {
  return Children.toArray(node).flatMap((el: any): any[] =>
    isValidElement(el) ? [el, ...walk((el.props as any).children)] : [el],
  );
}
