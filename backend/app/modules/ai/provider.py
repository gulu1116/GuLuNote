"""Explicit protocols; no tool execution and no fallback to mock in real mode."""

from contextvars import ContextVar
import time
from urllib.parse import urlparse
import httpx
from app.core.errors import Problem, require
from app.core.json_output import model_json, object_json

dispatch_guard = ContextVar("ai_dispatch_guard", default=None)
# Preserve request byte order. Agent mode and mock scenarios are local controls.
CHAT_PARAMETERS = {
    "temperature": lambda v: type(v) in (int, float) and 0 <= v <= 2,
    "max_tokens": lambda v: type(v) is int and 1 <= v <= 32768,
}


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


MAX_RESPONSE_BYTES = 2_000_000


def _check_status(status, fallback):
    if status in (401, 403):
        raise Problem("PROVIDER_AUTH_REQUIRED", "API Key 无效或没有权限，请编辑服务配置后重试", 422)
    if status == 429:
        raise Problem("PROVIDER_RATE_LIMIT", "调用频率或额度已达上限，请稍后重试", 422)
    if status >= 500:
        raise Problem("PROVIDER_UNAVAILABLE", "模型服务暂时不可用，请稍后重试", 503)
    require(status == 200, "PROVIDER_ERROR", fallback, 422)


def _request_json(client, method, url, **values):
    with client.stream(method, url, **values) as response:
        if response.status_code != 200:
            return response.status_code, response.headers, None
        content = bytearray()
        for chunk in response.iter_bytes(chunk_size=65536):
            require(len(content) + len(chunk) <= MAX_RESPONSE_BYTES,
                    "PROVIDER_FORMAT", "模型服务返回内容过大，请缩小请求后重试", 422)
            content.extend(chunk)
        try:
            value = object_json(content)
        except (ValueError, RecursionError):
            raise Problem("PROVIDER_FORMAT", "模型服务返回格式不符合要求", 422) from None
        return response.status_code, response.headers, value


def wire(provider, messages):
    params = provider["parameters_json"]
    allowed = {k: params[k] for k in CHAT_PARAMETERS if k in params}
    return httpx.Request("POST", "https://local.invalid", json={
        "model": provider["model"], "messages": messages, **allowed}).content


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
    content = wire(provider, messages)
    with httpx.Client(
        timeout=60, follow_redirects=False, trust_env=False, transport=transport
    ) as client:
        for attempt in range(1 if dispatch_guard.get() else 3):
            guard = dispatch_guard.get()
            if guard:
                guard(content)
            try:
                status, headers, payload = _request_json(client, "POST",
                    provider["endpoint"].rstrip("/") + "/chat/completions",
                    headers={"Authorization": "Bearer " + secret, "Content-Type": "application/json"},
                    content=content,
                )
            except httpx.HTTPError:
                if not guard and attempt < 2:
                    time.sleep(2 if attempt == 0 else 10)
                    continue
                raise Problem("PROVIDER_UNAVAILABLE", "模型服务连接失败", 503)
            if status == 429 or status >= 500:
                if not guard and attempt < 2:
                    try:
                        delay = min(60, max(0, float(headers.get("retry-after", "2"))))
                    except ValueError:
                        delay = 2
                    time.sleep(delay)
                    continue
            _check_status(status, "模型调用失败，请检查 API 地址和模型名称")
            try:
                text = payload["choices"][0]["message"]["content"]
                return model_json(text)
            except (ValueError, KeyError, IndexError, TypeError, RecursionError):
                raise Problem("PROVIDER_FORMAT", "模型返回格式不符合要求", 422)


def normalize_endpoint(endpoint):
    value = endpoint.strip().rstrip("/")
    for suffix in ("/chat/completions", "/models"):
        if value.endswith(suffix):
            return value[: -len(suffix)]
    return value


def list_models(provider, secret, transport=None):
    with httpx.Client(
        timeout=15, follow_redirects=False, trust_env=False, transport=transport
    ) as client:
        try:
            status, _, payload = _request_json(client, "GET",
                provider["endpoint"].rstrip("/") + "/models",
                headers={"Authorization": "Bearer " + secret},
            )
            _check_status(status, "此服务没有提供模型列表，可手动填写模型名称")
            data = payload["data"]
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
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            raise Problem(
                "PROVIDER_UNAVAILABLE", "无法读取模型列表，可手动填写模型名称", 422
            ) from None
