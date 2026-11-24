"""A synthetic knowledge-tool probe, with no access to the user's notes."""

from app.core.errors import require
from . import agent


class ProbeTools:
    def __init__(self, check):
        self.check = check
        self.searched = self.read = False

    def __call__(self, command):
        self.check()
        action, _ = agent.tool_command(command)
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
            {"role": "system", "content": "这是分三步执行的只读工具能力测试。初始没有提供资料，必须先请求search_notes，再用返回的note_id请求read_note，最后回答实际读到的校验值。前两步只返回工具动作JSON；第三步返回answer和citations。不能猜测，也不能用自然语言解释代替工具请求。"},
            {
                "role": "user",
                "content": '第一步只返回 {"action":"search_notes","query":"测试资料"}。收到搜索结果后，第二步返回read_note动作并使用结果中的note_id；读取成功后，第三步告诉我资料中的完整校验值并引用来源。',
            },
        ],
        generate,
        tools,
    )
    require(
        tools.searched
        and tools.read
        and isinstance(result.get("answer"), str)
        and "GULU-42" in result["answer"]
        and isinstance(result.get("citations"), list)
        and all(isinstance(value, str) for value in result["citations"])
        and set(result["citations"]) == {"E1"},
        "PROVIDER_FORMAT",
        "模型未完成搜索、读取和引用测试",
        422,
    )
    return result
