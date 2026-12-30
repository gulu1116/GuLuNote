"""Application-facing client for the isolated Codex sidecar."""

from concurrent.futures import ThreadPoolExecutor, wait
import os
import json
from pathlib import Path
from uuid import UUID, uuid5

import httpx
from app.core.errors import Problem
from app.codex_bridge.limits import MAX_BRIDGE_BYTES

MESSAGES = {
    "REVISION_CONFLICT": "授权操作已经过期，请刷新后重试",
    "CODEX_UNAVAILABLE": "Codex 授权服务未启动，请检查本机 Codex 服务",
    "CODEX_ISOLATION_NOT_READY": "Windows AI 隔离组件未就绪，请使用本版安装包修复安装",
    "CODEX_CALLBACK_BUSY": "登录回调端口 1455 被其他程序占用，请关闭对应登录窗口后重试，或使用设备码登录",
    "CODEX_CALLBACK_UNAVAILABLE": "Windows 登录回调不可用，请修复安装，或使用设备码登录",
    "CODEX_TIMEOUT": "Codex 请求超时，请检查账号状态后重试",
    "CODEX_REQUEST_FAILED": "Codex 未完成请求，请检查授权状态、设备授权设置和网络",
    "CODEX_LOGIN_PENDING": "已有授权等待完成，请完成或取消后重试",
    "CODEX_BUSY": "Codex 正在处理另一项请求，请稍后重试",
    "CODEX_ALREADY_DISPATCHED": "这项请求已经发送，请查看原请求结果",
    "CODEX_TOOL_REJECTED": "Codex 尝试使用未允许的能力，本次请求已停止",
    "PROVIDER_AUTH_REQUIRED": "请先在本机设置中完成 Codex 官方账号授权",
    "PROVIDER_ERROR": "Codex 调用未成功，请检查账号和模型权限",
    "PROVIDER_RATE_LIMIT": "Codex 额度不足或请求过于频繁，请稍后重试",
    "PROVIDER_CONTEXT_LIMIT": "本次模型上下文过大，请缩小资料范围或开启新会话",
    "PROVIDER_FORMAT": "Codex 返回格式不符合要求，请重试",
    "AI_CANCELLED": "请求已取消或输入条件已变化",
}


def turn_id(request, step):
    return str(uuid5(UUID(request["id"]), str(step)))


def turn_fields(provider, request_id, messages, epoch):
    return dict(request_id=request_id, model=provider["model"], messages=messages, library_epoch=epoch)


def wire(data):
    if os.name == "nt":
        return json.dumps(data, ensure_ascii=False).encode("utf-8")
    return httpx.Request("POST", "http://codex/call", json=data).content


def call(config, library_id, provider_id, action, _timeout=210, _authorize=None, **values):
    data = {"library_id": library_id, "provider_id": provider_id, "action": action, **values}
    if len(json.dumps(data, ensure_ascii=False).encode("utf-8")) > MAX_BRIDGE_BYTES:
        raise Problem("PROVIDER_CONTEXT_LIMIT", MESSAGES["PROVIDER_CONTEXT_LIMIT"], 422)
    content = wire(data)
    if os.name == "nt":
        from app.codex_bridge.transport import pipe_call

        try:
            if _authorize:
                _authorize(content)
            payload = pipe_call(os.environ["GULUNOTE_CODEX_PIPE"], {
                "library_id": library_id, "provider_id": provider_id, "action": action, **values,
            }, _timeout)
        except (OSError, ValueError, KeyError, TimeoutError):
            raise Problem("CODEX_UNAVAILABLE", MESSAGES["CODEX_UNAVAILABLE"], 503) from None
        if "error" in payload:
            code = payload["error"]
            raise Problem(code, MESSAGES.get(code, "Codex 请求未完成，请检查授权服务"), 422)
        return payload["data"]
    ipc = Path(os.getenv("GULUNOTE_CODEX_IPC") or config.root / "runtime/codex")
    socket = os.getenv("GULUNOTE_CODEX_SOCKET") or str(ipc / "bridge.sock")
    if not Path(socket).is_socket():
        raise Problem("CODEX_UNAVAILABLE", MESSAGES["CODEX_UNAVAILABLE"], 503)
    try:
        with httpx.Client(
            transport=httpx.HTTPTransport(uds=socket), timeout=_timeout, trust_env=False
        ) as http:
            if _authorize:
                _authorize(content)
            result = http.post("http://codex/call", content=content,
                               headers={"Content-Type": "application/json"})
            payload = result.json()
    except (httpx.HTTPError, ValueError):
        raise Problem("CODEX_UNAVAILABLE", MESSAGES["CODEX_UNAVAILABLE"], 503) from None
    if result.status_code != 200:
        code = payload.get("error", "CODEX_REQUEST_FAILED")
        raise Problem(code, MESSAGES.get(code, "Codex 请求未完成，请检查授权服务"), 422)
    return payload["data"]


def invoke(config, library_id, epoch, provider, request_id, messages, still_valid, authorize=None):
    # Separate HTTP requests allow cancellation while the turn waits on the model.
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(
            call,
            config,
            library_id,
            provider["id"],
            "invoke",
            _authorize=authorize,
            **turn_fields(provider, request_id, messages, epoch),
        )
        # A completed call can itself raise TimeoutError. Poll only while it is pending.
        while not wait([future], timeout=0.3).done:
            if not still_valid():
                call(config, library_id, provider["id"], "cancel", request_id=request_id, library_epoch=epoch)
                raise Problem("AI_CANCELLED", MESSAGES["AI_CANCELLED"], 409)
        return future.result()
