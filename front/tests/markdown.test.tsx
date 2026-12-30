import "fake-indexeddb/auto";
import { beforeEach, expect, it, vi } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { AnswerMarkdown, MarkdownView } from "../src/components/MarkdownView";

const notes = vi.hoisted(() => [] as { id: string; title: string }[]);
const preferences = vi.hoisted(() => ({
  footnotes: false,
  toc: false,
  html: false,
}));
vi.mock("../src/data/context", () => ({
  useLibrary: () => ({
    mode: "api",
    data: { preferences, notes, assets: [], listingGeneration: 1 },
    notify: () => {},
  }),
}));
const render = (body: string) =>
  renderToStaticMarkup(
    <MemoryRouter>
      <MarkdownView body={body} />
    </MemoryRouter>,
  );

it("resolves encoded note links even without a literal note scheme", () => {
  notes.push({ id: "x", title: "旧标题" }, { id: "x", title: "新标题" });
  try {
    const html = render('[链接](note&#x3a;x "自动标题")');
    expect(html).toContain('title="新标题">新标题</button>');
    expect(html).not.toContain("无效引用");
  } finally {
    notes.length = 0;
  }
});

it("keeps generated headings and tables in the answer reading layout", () => {
  const html = renderToStaticMarkup(
    <MemoryRouter>
      <AnswerMarkdown body={"# 年度回顾\n\n| 项目 |\n| --- |\n| 读书 |"} />
    </MemoryRouter>,
  );
  expect(html).toMatch(/^<div class="reading-block ai-markdown"><h1\b/);
  expect(html).toContain("<table>");
});

it("highlights declared code languages while preserving literal HTML and unknown languages", () => {
  const code = render(
    '```python\nif True:\n    print("<script>literal</script>")\n```',
  );
  expect(code).toContain('class="hljs-keyword"');
  expect(code).toContain('class="hljs-string"');
  expect(code).not.toContain("<script>");
  expect(render("```unknown-language\n原文\n```")).toContain("原文");
});
beforeEach(() =>
  Object.assign(preferences, { footnotes: false, toc: false, html: false }),
);

it("preserves raw footnotes when disabled and renders navigable references when enabled", () => {
  const body = "正文[^1]\n\n[^1]: 脚注说明\n";
  expect(render(body)).toContain("正文[^1]");
  expect(render(body)).not.toContain("data-footnotes");
  preferences.footnotes = true;
  const html = render(body);
  expect(html).toContain("data-footnotes");
  const targets = [...html.matchAll(/href="#([^"]+)"/g)].map((m) => m[1]);
  expect(targets.length).toBeGreaterThan(0);
  for (const id of targets) expect(html).toContain(`id="${id}"`);
});

it("resolves forward anchors without changing direct or unmatched targets", () => {
  preferences.html = true;
  const html = render(
    "[先](#a) [原](#user-content-a) [无](#missing) [首](#)\n\n" +
      '<div id="a"><span id="user-content-a">内容</span><span id=""></span></div>',
  );
  expect(html).toContain('href="#user-content-a">先</a>');
  expect(html).toContain('href="#user-content-a">原</a>');
  expect(html).toContain('href="#missing">无</a>');
  expect(html).toContain('href="#">首</a>');
});

it("enables a table of contents without mistaking code samples for headings", () => {
  preferences.toc = true;
  const html = render("# 真实标题\n\n```md\n# 代码样例\n```\n");
  expect(html).toContain('href="#user-content-heading-1"');
  expect(html).toContain('id="user-content-heading-1"');
  expect(html).not.toContain('href="#user-content-heading-2"');
});

it("keeps HTML disabled by default and only renders safe formatting after opt-in", () => {
  const body =
    '<div><strong>安全排版</strong><script>window.bad=1</script><iframe src="https://evil.invalid"></iframe><img src="x" onerror="window.bad=2"><a href="javascript:alert(1)">危险链接</a></div>';
  expect(render(body)).not.toContain("<strong>");
  preferences.html = true;
  const html = render(body);
  expect(html).toContain("<strong>安全排版</strong>");
  for (const unsafe of [
    "<script",
    "<iframe",
    "onerror",
    "javascript:",
    "window.bad",
  ])
    expect(html).not.toContain(unsafe);
});

it("preserves math rendering after HTML sanitization", () => {
  expect(render("行内 $x^2$\n\n$$\nx^2+y^2\n$$")).toContain('class="katex"');
});

it("keeps links outside the loaded page usable before title lookup", () => {
  const html = render("[夜校图卡](note:5dbd3eda-f775-46bd-a233-46b9ba6a51d0)");
  expect(html).toContain('class="inline-link"');
  expect(html).not.toContain("已删除");
  expect(render("[无效](note:../settings)")).not.toContain("inline-link");
});
