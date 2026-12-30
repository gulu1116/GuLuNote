import "fake-indexeddb/auto";
import { afterEach, expect, it, vi } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { WritingMenu } from "../src/components/WritingMenu";
import { newNote } from "../src/lib/domain";
import type { Note } from "../src/data/types";

const data = vi.hoisted(() => ({ folders: [], notes: [] as Note[] }));
vi.mock("../src/data/context", () => ({ useLibrary: () => ({ data }) }));
afterEach(() => vi.unstubAllGlobals());

it("skips note lookup for blocks and stops after the first thirty other notes", () => {
  vi.stubGlobal("window", { innerWidth: 800 });
  let last = 0;
  data.notes = Array.from({ length: 300 }, (_, i) => {
    const item = newNote(String(i), "work", null, { title: "笔记-" + i + "。" });
    return {
      ...item,
      get id() {
        last = Math.max(last, i);
        return item.id;
      },
    };
  });
  const render = (kind: "reference" | "block") =>
    renderToStaticMarkup(
      <WritingMenu
        note={data.notes[1]}
        command={{ kind, apply: vi.fn() }}
        onClose={vi.fn()}
      />,
    );
  const blocks = render("block");
  expect(blocks).toContain("小标题");
  expect(blocks).not.toContain("笔记-");
  const blockLimit = last;
  last = 0;
  const refs = render("reference");
  expect(refs.match(/笔记-\d+。/g)).toEqual(
    data.notes.slice(0, 31).filter((_, i) => i !== 1).map((n) => n.title),
  );
  expect([blockLimit, last]).toEqual([0, 30]);
});
