"""Explicit protocols; no tool execution and no fallback to mock in real mode."""

import json
from contextvars import ContextVar
import time
from urllib.parse import urlparse
import httpx
from app.core.errors import Problem, require

dispatch_guard = ContextVar("ai_dispatch_guard", default=None)


def validate_endpoint(endpoint, mode):
    try:
        u = urlparse(endpoint)
        u.port
    except ValueError:
        raise Problem("INVALID_INPUT", "服务地址无效", 422)
    require(
        not u.username and not u.password and not u.query and not u.fragment,
        "INVALID_INPUT",
        "服务地址不允许内嵌凭据或查询参数",
        422,
    )
    require(
        bool(u.hostname)
        and (
            u.scheme == "https"
            or (mode == "test" and u.scheme == "http" and u.hostname in {"127.0.0.1", "localhost"})
        ),
        "INVALID_INPUT",
        "服务地址必须使用HTTPS",
        422,
    )


def invoke(provider, secret, messages, kind, transport=None):
    require(provider["kind"] != "codex", "CODEX_UNAVAILABLE", "Codex 请求必须使用独立授权服务", 503)
    if provider["kind"] == "mock":
        scenario = provider["parameters_json"].get("scenario", "success")
        if scenario != "success":
            raise Problem("MOCK_" + scenario.upper(), "模拟服务故障：" + scenario, 503)
        if kind == "analysis":
            return {
                "summary": "模拟摘要，用于验证确认流程",
                "keywords": ["模拟"],
                "folder_candidates": [],
                "tag_suggestions": ["模拟"],
            }
        return {"answer": "模拟回答：根据本次提供的资料整理。", "citations": ["E1"], "mock": True}
    params = provider["parameters_json"]
    allowed = {k: params[k] for k in ["temperature", "max_tokens"] if k in params}
    with httpx.Client(
        timeout=60, follow_redirects=False, trust_env=False, transport=transport
    ) as client:
        for attempt in range(3):
            guard = dispatch_guard.get()
            if guard:
                guard()
            try:
                r = client.post(
                    provider["endpoint"].rstrip("/") + "/chat/completions",
                    headers={"Authorization": "Bearer " + secret},
                    json={"model": provider["model"], "messages": messages, **allowed},
                )
            except (httpx.TimeoutException, httpx.NetworkError):
                if attempt < 2:
                    time.sleep(2 if attempt == 0 else 10)
                    continue
                raise Problem("PROVIDER_UNAVAILABLE", "模型服务连接失败", 503)
            if r.status_code == 429 or r.status_code >= 500:
                if attempt < 2:
                    try:
                        delay = min(60, max(0, float(r.headers.get("retry-after", "2"))))
                    except ValueError:
                        delay = 2
                    time.sleep(delay)
                    continue
            require(
                r.status_code == 200,
                "PROVIDER_AUTH_REQUIRED" if r.status_code in {401, 403} else "PROVIDER_ERROR",
                "模型服务调用失败，请检查配置",
                422,
            )
            try:
                text = r.json()["choices"][0]["message"]["content"]
                result = json.loads(text)
                require(isinstance(result, dict), "PROVIDER_FORMAT", "模型未返回对象", 422)
                return result
            except (ValueError, KeyError, IndexError, TypeError):
                raise Problem("PROVIDER_FORMAT", "模型返回格式不符合要求", 422)


def normalize_endpoint(endpoint):
    value = endpoint.strip().rstrip("/")
    suffix = "/chat/completions"
    return value[: -len(suffix)] if value.endswith(suffix) else value


def list_models(provider, secret, transport=None):
    with httpx.Client(
        timeout=15, follow_redirects=False, trust_env=False, transport=transport
    ) as client:
        try:
            response = client.get(
                provider["endpoint"].rstrip("/") + "/models",
                headers={"Authorization": "Bearer " + secret},
            )
            require(
                response.status_code == 200,
                "PROVIDER_ERROR",
                "无法读取模型列表，可手动填写模型名称",
                422,
            )
            data = response.json()["data"]
            require(isinstance(data, list), "PROVIDER_FORMAT", "模型列表格式不正确", 422)
            return {
                "items": [
                    {"model": row["id"]}
                    for row in data[:1000]
                    if isinstance(row, dict)
                    and isinstance(row.get("id"), str)
                    and 0 < len(row["id"]) <= 255
                ]
            }
        except (httpx.HTTPError, ValueError, KeyError):
            raise Problem(
                "PROVIDER_UNAVAILABLE", "无法读取模型列表，可手动填写模型名称", 422
            ) from None
