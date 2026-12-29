from app.modules.captures.inline import toggle
from app.modules.notes.document_parser import checkboxes


def test_checkbox_toggle_keeps_whitespace_lines_and_code_intact():
    source = "> \u3000\r\n> \f\r\n> [ ] 记录\r\n> [x] 后续\r\n\r\n~~~\r\n> [ ] 示例\r\n~~~\r\n"
    rows = list(checkboxes(source))
    assert [(r["position"], r["checked"], r["excerpt"]) for r in rows] == [
        (2, False, "记录"), (3, True, "后续"),
    ]
    assert toggle(source, rows[0], True) == source.replace("[ ] 记录", "[x] 记录")
    assert toggle(source, rows[1], False) == source.replace("[x] 后续", "[ ] 后续")


def test_quoted_todos_check_for_inline_code_at_most_once_per_block():
    from app.modules.notes.document_parser import parser

    class Counted(list):
        scans = 0

        def __iter__(self):
            self.scans += 1
            return super().__iter__()

    body = "\r\n".join(f"> [ ] 第{i}行" for i in range(80))
    for suffix, count in (("", 80), ("\r\n> `代码 [ ] 示例`", 1), (r" \`", 80)):
        source = body + suffix
        tokens = parser.parse(source)
        block, = (token for token in tokens if token.type == "inline")
        block.children = Counted(block.children)
        rows = list(checkboxes(source, tokens))
        assert [row["position"] for row in rows] == list(range(count))
        assert block.children.scans <= 1


def test_only_real_markdown_checkboxes_are_indexed():
    source = r"""# 正文
- [ ] 同名
> - [x] 同名
> [ ] 引用
- \[ ] 转义
\- [ ] 转义
`- [ ] 行内`

普通段落

    - [ ] 缩进

~~~
- [ ] 示例
~~~

## 模板示例
- [ ] 模板里的待办
## 正文末尾
* [X] 收尾
"""
    items = list(checkboxes(source))
    assert [r["excerpt"] for r in items] == ["同名", "同名", "引用", "收尾"]
    assert [r["checked"] for r in items] == [False, True, False, True]
    assert toggle(source, items[1], False) == source.replace("> - [x]", "> - [ ]")
