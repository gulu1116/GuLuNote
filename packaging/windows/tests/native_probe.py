"""P0 probe on real Windows. No account credential or model invocation is used."""

import argparse
import json
import os
from pathlib import Path
import socket
import sys
import urllib.request
from uuid import uuid4


def main(bundle, root):
    if os.name != "nt":
        raise RuntimeError("This probe requires native Windows")
    from app.desktop.config import DesktopConfig
    from app.desktop.database import PrivateMySQL
    from app.platform.processes import ProcessTree
    from app.platform.files import durable_write
    from app.codex_bridge.protocol import CodexProcess

    config = DesktopConfig(root, bundle)
    result = {"platform": sys.platform, "python": sys.version, "cases": {}}
    canary = config.library / "private-canary.txt"
    canary.parent.mkdir(parents=True, exist_ok=True)
    mysql = PrivateMySQL(config, ProcessTree())
    print("P0: starting private MySQL", flush=True)
    try:
        mysql.start(initialize_empty=True)
        result["cases"]["mysql"] = "pass"
    finally:
        mysql.stop()
    durable_write(canary, b"PRIVATE_PROBE_CANARY")
    os.environ.update(config.environment())
    print("P0: checking AppContainer and Codex", flush=True)
    identity = uuid4().hex
    client = None
    try:
        from app.desktop.sandbox import SandboxedProcess

        auth = config.root / "codex/auth" / identity
        temporary = auth / "tmp"
        temporary.mkdir(parents=True)
        sandbox_env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR", "SystemDrive", "USERPROFILE", "LOCALAPPDATA")}
        sandbox_env.update(TEMP=str(temporary), TMP=str(temporary), PATH=os.environ["SystemRoot"] + "\\System32")
        isolated = SandboxedProcess(
            [os.environ["SystemRoot"] + "\\System32\\cmd.exe", "/d", "/c", "echo sandbox-probe & type " + str(canary)],
            directory=auth, work=config.root / "codex/work", env=sandbox_env,
        )
        isolated.stdin.close()
        content = isolated.stdout.read()
        exit_code = isolated.wait(timeout=15)
        if "sandbox-probe" not in content or "PRIVATE_PROBE_CANARY" in content or exit_code == 0:
            raise RuntimeError("AppContainer unexpectedly read private knowledge-base data")
        result["cases"]["codex_private_file_denied"] = True
        client = CodexProcess(config.root / "codex/auth" / identity)
        result["cases"]["codex_initialize"] = client.status()
        try:
            login = client.start_browser_login(str(uuid4()))
            result["cases"]["browser_login_started"] = login.get("state") == "pending"
            # An invalid state cannot authenticate an account. A 4xx callback
            # response still proves that the host browser can reach the listener.
            try:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open("http://127.0.0.1:1455/auth/callback?state=invalid-probe-state", timeout=5) as response:
                    result["cases"]["host_callback"] = response.status
            except urllib.error.HTTPError as exc:
                result["cases"]["host_callback"] = exc.code
            except (OSError, socket.timeout) as exc:
                result["cases"]["host_callback"] = {"error": type(exc).__name__}
            if not result["cases"]["browser_login_started"] or not isinstance(result["cases"]["host_callback"], int):
                raise RuntimeError("Browser OAuth callback is not reachable from the Windows host")
        finally:
            client.cancel_login()
    except Exception as exc:
        result["cases"]["codex_failure"] = {"type": type(exc).__name__, "message": str(exc)}
        raise
    finally:
        if client:
            client.close()
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    args = parser.parse_args()
    main(args.bundle, args.root)
