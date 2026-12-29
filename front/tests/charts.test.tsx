import { renderToStaticMarkup as render } from "react-dom/server";
import { expect, it, vi } from "vitest";
import {
  BarChart,
  Donut,
  Kpis,
  Legend,
  type Bin,
} from "../src/components/Charts";

it("keeps semantic metrics and only makes selectable cards buttons", () => {
  const items = [{ label: "完成率", value: "—", hint: "暂无记录", ring: null }];
  const summary = render(<Kpis items={items} />);
  expect(summary).toContain('<dl class="kpis"');
  expect(summary).toContain('<dt class="kpi-head">');
  expect(summary).toContain('<dd class="kpi-hint">暂无记录</dd>');
  expect(summary).not.toMatch(/button|aria-pressed/);
  const active = render(
    <Kpis items={items} selected="完成率" onSelect={() => {}} />,
  );
  expect(active).toContain('<button type="button"');
  expect(active).toContain('aria-pressed="true"');
  expect(active).toContain('<small class="kpi-hint">暂无记录</small>');
});

it("uses the same value for visible, hover and screen reader text", () => {
  const bins: Bin[] = [
    { key: "1", label: "周一", title: "第一天", values: [-12.75, 0] },
  ];
  const props = {
    label: "变化",
    unit: " 字",
    bins,
    series: [
      { name: "写作", tone: "blue" as const },
      { name: "编辑", tone: "teal" as const },
    ],
  };
  const calls = vi.spyOn(Number.prototype, "toLocaleString");
  let chart: string;
  try {
    chart = render(
      <BarChart
        {...props}
        onSelect={() => {}}
        isSelected={(_, s) => s === 1}
      />,
    );
    // Three ticks plus one format per value, regardless of how many times it is displayed.
    expect(
      calls.mock.calls.filter(([locale]) => locale === "zh-CN"),
    ).toHaveLength(5);
  } finally {
    calls.mockRestore();
  }
  expect(chart).toContain('data-signed="true"');
  expect(chart).toContain('<b class="bar-value">-12.8</b>');
  expect(chart).toContain('title="第一天 · 写作 -12.8 字"');
  expect(chart).toContain('aria-label="第一天 · 写作 -12.8 字"');
  expect(chart).toContain('aria-pressed="true"');
  expect(render(<BarChart {...props} />)).toContain(
    "第一天：写作 -12.8，编辑 0",
  );
});

it("preserves static and selectable legend entries including zeroes", () => {
  const items = [
    { key: "done", name: "完成", tone: "teal" as const, value: 0 },
  ];
  const list = render(<Legend items={items} />);
  expect(list).toContain("完成<b>0</b>");
  expect(list).not.toContain("aria-pressed");
  const donut = render(
    <Donut center="0" segments={items} label="统计" onSelect={() => {}} />,
  );
  expect(donut).toContain('aria-pressed="false"');
  expect(donut).toContain("<b>0</b><small>—</small>");
});
