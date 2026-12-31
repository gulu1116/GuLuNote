"""Original field guides and linked reading cards."""

from io import BytesIO
from pathlib import Path
from PIL import Image, ImageDraw
from .commands import API, data, command, get, post, complete, upload, edit, recycle


def shelves():
    groups = []
    titles = set()
    for line in Path(__file__).with_name("手记.txt").read_text(encoding="utf-8").splitlines():
        if line.startswith("# "):
            _, section, topic, brief = line.split(" ", 3)
            rows = []
            groups.append((section, topic, brief, rows))
        elif line.strip():
            title, fact, exercise = line.split("|")
            if title in titles or not all((title, fact, exercise)):
                raise ValueError(title)
            titles.add(title)
            rows.append((title, fact, exercise))
    return groups


def attach(c, nid):
    canvas = Image.new("RGB", (920, 340), "#f7f2df")
    pen = ImageDraw.Draw(canvas)
    for x, y in [(140, 70), (350, 98), (580, 76), (780, 125)]:
        pen.ellipse((x - 48, y - 48, x + 48, y + 48), fill="#86a687")
    pen.line([(0, 245), (270, 270), (640, 240), (920, 275)], fill="#89bac9", width=102)
    pen.line([(96, 115), (96, 340)], fill="#925d42", width=38)
    pen.line([(96, 153), (300, 170), (620, 150), (840, 186)], fill="#bc732f", width=9)
    for x, y in [(96, 153), (300, 170), (620, 150), (840, 186)]:
        pen.ellipse((x - 12, y - 12, x + 12, y + 12), fill="#a4422c")
    image = BytesIO()
    canvas.save(image, "PNG")
    raw = image.getvalue()
    session = data(
        post(
            c,
            "/uploads",
            note_id=nid,
            category="image",
            file_name="河岸路线.png",
            declared_mime="image/png",
            expected_bytes=len(raw),
        )
    )
    aid = complete(c, session["upload_id"], raw)
    upload(c, nid, "旧桥 → 白杨林 → 饮水点 → 渡口\n返程走堤顶，避开石阶。".encode(), "随身路书.txt")
    pdf = BytesIO()
    canvas.save(pdf, "PDF", resolution=110)
    upload(c, nid, pdf.getvalue(), "河岸地图.pdf")
    return f"![旧桥至渡口，红点依次为旧桥、白杨林、饮水点和渡口](asset:{aid})"


def build(c, roots):
    def add(path, **fields):
        return data(post(c, path, **fields))["id"]

    def read(nid):
        return get(c, API + "/notes/" + nid)

    def flag(nid, key):
        data(c.put(API + f"/notes/{nid}/{key}", json=command(read(nid), value=True)))

    guides = []
    parents = {}
    groups = shelves()
    for index, (section, topic, brief, rows) in enumerate(groups):
        if section not in parents:
            parents[section] = add(
                "/folders",
                parent_id=roots[section],
                name={"life": "沿途见闻", "study": "学习笔记", "work": "工作手册"}[section],
            )
        folder = add("/folders", parent_id=parents[section], name=topic)
        guide = add("/notes", folder_id=folder, title=topic + " · 导读", markdown=brief)
        guides.append(guide)
        # The dashboard cuts raw Markdown at 320 characters before rendering links.
        overview = "## 观察线索\n\n" + "\n\n".join(
            f"**{title}**　{fact}。" for title, fact, _ in rows
        )
        summary = [
            brief,
            overview,
            "读完后选一个身边的例子，先写下自己的判断。再从下表挑一项练习，对照实际结果，看看哪一点与预想不同。",
            "## 选题与实践",
            "|阅读卡片|可尝试的动作|\n|---|---|",
        ]
        for i, (title, fact, exercise) in enumerate(rows):
            other, detail, practice = rows[(i + 1) % len(rows)]
            body = f"## {title}\n\n{fact}。\n\n### 动手试试\n\n- [ ] {exercise}\n\n### 关联阅读 · {other}\n\n{detail}。也可以试着{practice}。\n\n[回到{topic}](note:{guide})"
            nid = add("/notes", title=title, markdown=body, folder_id=folder)
            summary[-1] += f"\n|[{title}](note:{nid})|{exercise}|"
            if i < 6:
                data(
                    c.patch(
                        API + f"/notes/{nid}/metadata",
                        json=command(
                            read(nid),
                            note_type=["How", "Ref", "Exp", "Ask", "Idea", "Log"][i],
                            remark=brief,
                            next_step=exercise,
                            new_tag_names=[
                                topic,
                                ["实践", "资料", "经验", "问题", "灵感", "观察"][i],
                            ],
                        ),
                    )
                )
            if i == 0:
                flag(nid, "favorite")
        if index == 0:
            summary.extend(
                [
                    attach(c, guide),
                    "### 复访清单\n\n- [x] 在地图上标注旧桥\n- [ ] 确认渡口班次\n- [ ] 核验坡道宽度",
                ]
            )
        text = "\n\n".join(summary)
        if "](note:" in text[:320]:
            raise ValueError(topic)
        edit(c, {"id": guide}, text, save_kind="manual")
        if index < 2:
            flag(guide, "pin")
    for section, parent in parents.items():
        parts = []
        for code, topic, brief, rows in groups:
            if code == section:
                parts.append(
                    f"## {topic}\n\n> {brief}\n\n"
                    + "\n\n".join(
                        f"**{title}**　{fact}。{exercise}。" for title, fact, exercise in rows
                    )
                )
        add(
            "/notes",
            folder_id=parent,
            title={
                "work": "从访谈到展出 · 编辑手册",
                "life": "散步时看见的城市 · 观察合辑",
                "study": "在身边做实验 · 学习合辑",
            }[section],
            markdown="\n\n---\n\n".join(parts),
        )
    directory = (
        "## 周末研究室\n\n从感兴趣的主题开始。每份导读都收录了观察卡和可以亲手做的练习。\n\n"
        + "\n\n".join(
            f"**{label}**　" + "、".join(topic for code, topic, _, _ in groups if code == section)
            for section, label in [("life", "生活"), ("study", "学习"), ("work", "工作")]
        )
        + "\n\n## 推荐路线\n\n如果只有十分钟，先读《桥下坡道》，想想同一段路为什么要走两个方向。如果准备做一次周末调查，从《河岸慢行地图》开始，带上路书，用《访谈方法》里的追问补齐沿途的故事。回来后可以按《小报改版》里的办法，把路线和照片整理到一张纸上。\n\n## 专题入口\n\n"
        + "\n".join(
            f"- [{topic}](note:{nid}) · {brief}"
            for (_, topic, brief, _), nid in zip(groups, guides)
        )
    )
    if "](note:" in directory[:320]:
        raise ValueError("目录介绍太短")
    start = add("/notes", title="从这里开始 · 周末研究室", markdown=directory)
    flag(start, "pin")
    flag(
        add(
            "/notes",
            folder_id=roots["work"],
            title="上季展览闭幕纪要",
            markdown="最后一批作品已经归还作者。下次提前印制大字版图录。",
        ),
        "archive",
    )
    trash = add("/notes", title="旧版集合通知", markdown="原定桥下集合，雨后改在图书馆门厅。")
    data(recycle(c, "note", trash, read(trash)["revision"]))
    return guides
