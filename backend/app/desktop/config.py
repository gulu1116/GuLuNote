"""Per-user installation state. Secrets never enter runtime.json."""

import json
import os
from pathlib import Path
import secrets
import socket
from uuid import uuid4

from app.infrastructure.runtime_gate import atomic_json
from app.platform.files import durable_write, restrict_private_path
from app.platform.processes import resource_root


def available_port(preferred):
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", preferred))
        except OSError:
            probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class DesktopConfig:
    def __init__(self, root=None, bundle=None):
        default = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local/share")) / "GuLuNote"
        self.root = Path(root or os.getenv("GULUNOTE_DESKTOP_ROOT", default)).resolve()
        self.bundle = Path(bundle or resource_root()).resolve()
        if os.name == "nt":
            import win32api
            import win32file

            if str(self.root).startswith("\\\\") or win32file.GetDriveType(self.root.anchor) != 3:
                raise ValueError("知识库必须保存在本机固定磁盘")
            if win32api.GetVolumeInformation(self.root.anchor)[4] != "NTFS":
                raise ValueError("当前安装版要求使用 NTFS 磁盘保存知识库")
        self.path = self.root / "config/runtime.json"
        initializing = not self.path.exists()
        self.root.mkdir(parents=True, exist_ok=True)
        if initializing:
            # Later status checks and duplicate launches must retain the exact,
            # non-inherited metadata grants of already-running AppContainers.
            restrict_private_path(self.root)
        for name in ("config", "secrets", "runtime", "logs", "mysql", "library", "codex"):
            (self.root / name).mkdir(exist_ok=True)
        if self.path.exists():
            self.values = json.loads(self.path.read_text(encoding="utf-8"))
            if self.values.get("config_version") != 1:
                raise ValueError("不支持的本机配置版本，原配置已保留")
        else:
            self.values = dict(
                config_version=1, installation_id=str(uuid4()),
                http_port=available_port(18080), mysql_port=available_port(13306),
                mysql_schema="gulunote", lan_enabled=False,
            )
            self.save()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.values['http_port']}"

    @property
    def library(self):
        return self.root / "library"

    @property
    def pipe(self):
        import hashlib

        identity = hashlib.sha256(str(self.root).encode()).hexdigest()[:24]
        return rf"\\.\pipe\GuLuNote-{identity}-codex"

    def save(self):
        atomic_json(self.path, self.values)

    def credentials(self):
        path = self.root / "secrets/database.dpapi"
        if os.name != "nt":
            raise RuntimeError("桌面凭据仅支持 Windows；Linux 使用现有原生或 Compose 配置")
        import win32crypt

        if path.exists():
            raw = win32crypt.CryptUnprotectData(path.read_bytes(), None, None, None, 0)[1]
            return json.loads(raw)
        values = {name: secrets.token_urlsafe(36) for name in ("root", "app")}
        encrypted = win32crypt.CryptProtectData(json.dumps(values).encode(), "GuLuNote database", None, None, None, 0)
        durable_write(path, encrypted)
        return values

    def environment(self):
        from sqlalchemy.engine import URL

        values = self.values
        env = dict(os.environ)
        env.update(
            GULUNOTE_DB_URL=URL.create(
                "mysql+pymysql", username="gulunote", password=self.credentials()["app"],
                host="127.0.0.1", port=values["mysql_port"], database=values["mysql_schema"],
                query={"charset": "utf8mb4"},
            ).render_as_string(hide_password=False),
            GULUNOTE_DATA_ROOT=str(self.library), GULUNOTE_MODE="real",
            GULUNOTE_FRONT_DIST=str(self.bundle / "front/dist"),
            GULUNOTE_BIND="127.0.0.1", GULUNOTE_PORT=str(values["http_port"]),
            GULUNOTE_RENDER_ORIGIN=self.url,
            GULUNOTE_HOSTS=",".join(["127.0.0.1", "localhost", *values.get("lan_hosts", [])]),
            GULUNOTE_ORIGINS=",".join([self.url, f"http://localhost:{values['http_port']}", *values.get("lan_origins", [])]),
            GULUNOTE_CODEX_PIPE=self.pipe,
            GULUNOTE_CODEX_BINARY=str(self.bundle / "codex/codex.exe"),
            GULUNOTE_CODEX_AUTH=str(self.root / "codex/auth"),
            GULUNOTE_CODEX_WORK=str(self.root / "codex/work"),
            GULUNOTE_DESKTOP_ROOT=str(self.root),
            PLAYWRIGHT_BROWSERS_PATH=str(self.bundle / "playwright"),
            PYTHONUTF8="1", PYTHONIOENCODING="utf-8",
        )
        for field in ("GULUNOTE_TLS_CERT", "GULUNOTE_TLS_KEY", "GULUNOTE_LAN_PORT"):
            env.pop(field, None)
        if values.get("tls_cert"):
            env.update(GULUNOTE_TLS_CERT=values["tls_cert"], GULUNOTE_TLS_KEY=values["tls_key"], GULUNOTE_LAN_PORT=str(values.get("lan_port", 8443)))
        return env
