"""A synthetic knowledge-tool probe, with no access to the user's notes."""

from app.core.errors import require
from . import agent


class ProbeTools:
    def __init__(self, check):
        self.check = check
        self.searched = self.read = False

    def __call__(self, command):
        self.check()
        action = command.get("action")
        require(action in {"search_notes", "read_note"}, "AGENT_TOOL_REJECTED", "工具测试失败", 422)
        if action == "search_notes":
            self.searched = True
            excerpt = "测试资料中保存了一个校验值，请读取完整资料。"
        else:
            require(
                self.searched and command.get("note_id") == "probe-note",
                "AGENT_SCOPE_VIOLATION",
                "测试资料范围不正确",
                422,
            )
            self.read = True
            excerpt = "校验值是 GULU-42。"
        return {
            "items": [
                {
                    "note_id": "probe-note",
                    "evidence_id": "E1",
                    "title": "测试资料",
                    "path": ["测试资料"],
                    "excerpt": excerpt,
                }
            ]
        }


def run(generate, check):
    tools = ProbeTools(check)
    result = agent.run(
        [
            {"role": "system", "content": "完成知识库工具测试，最终只返回 answer 和 citations。"},
            {
                "role": "user",
                "content": "请先搜索测试资料，再读取完整资料，告诉我其中的校验值并引用来源。",
            },
        ],
        generate,
        tools,
    )
    require(
        tools.searched
        and tools.read
        and "GULU-42" in result.get("answer", "")
        and set(result.get("citations", [])) == {"E1"},
        "PROVIDER_FORMAT",
        "模型未完成搜索、读取和引用测试",
        422,
    )
    return result
