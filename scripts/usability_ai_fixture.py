"""Local synthetic model for browser acceptance. Never forwards requests externally."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time


class SyntheticModel:
    def __init__(self):
        self.calls = 0
        self.fail_next = False
        self.slow_next = False
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                body = json.dumps({"data": [{"id": "synthetic-agent"}]}).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                assert self.headers["Authorization"] == "Bearer synthetic-acceptance-only"
                fixture.calls += 1
                if fixture.slow_next:
                    fixture.slow_next = False
                    time.sleep(2)
                messages = payload["messages"]
                tool_messages = [
                    m
                    for m in messages
                    if m["role"] == "user" and m["content"].startswith("工具结果")
                ]
                if fixture.fail_next:
                    fixture.fail_next = False
                    result = {"action": "forbidden"}
                elif "连接测试" in messages[0]["content"]:
                    result = {"answer": "ok", "citations": []}
                elif not tool_messages:
                    result = {"action": "search_notes", "query": "验收"}
                elif len(tool_messages) == 1:
                    found = json.loads(tool_messages[0]["content"].split("：", 1)[1])["items"][0]
                    result = {"action": "read_note", "note_id": found["note_id"], "query": "校验"}
                else:
                    if "完成知识库工具测试" in messages[0]["content"]:
                        answer = {"answer": "校验值 GULU-42", "citations": ["E1"]}
                    elif "summary字符串" in messages[0]["content"]:
                        answer = {
                            "summary": "已有分析结果",
                            "keywords": ["验收"],
                            "folder_candidates": [],
                            "tag_suggestions": ["已核对"],
                        }
                    else:
                        answer = {
                            "answer": "## 资料回答\n\n已读取验收资料。\n\n- 可以继续检查",
                            "citations": ["E1"],
                        }
                    result = {"action": "final", "result": answer}
                body = json.dumps(
                    {"choices": [{"message": {"content": json.dumps(result, ensure_ascii=False)}}]}
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"

    def close(self):
        self.server.shutdown()
        self.server.server_close()
