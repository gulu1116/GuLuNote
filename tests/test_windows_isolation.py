"""Exercise the Windows boundary with the real installed, pinned Codex binary."""

import json
import os
from pathlib import Path
import socket
import sys
from uuid import uuid4
import urllib.request
import urllib.error

import pytest

from app.desktop.isolation_host import trusted_image


@pytest.mark.parametrize("image,allowed", [
    (r"C:\Program Files\GuLuNote\versions\0.2.0\_internal\codex\codex.exe", True),
    (r"c:\PROGRAM FILES\gulunote\versions\0.2.0-test.1\_internal\codex\CODEX.EXE", True),
    (r"C:\Program Files\GuLuNoteOther\versions\0.2.0\_internal\codex\codex.exe", False),
    (r"C:\Program Files\GuLuNote\versions\0.2.0\_internal\codex\cmd.exe", False),
    (r"C:\Program Files\GuLuNote\versions\unknown\_internal\codex\codex.exe", False),
    (r"C:\Program Files\GuLuNote\versions\0.2.0\..\..\codex\codex.exe", False),
    (r"C:\Users\Public\codex.exe", False),
])
def test_callback_host_recognizes_only_installed_versioned_codex_images(image, allowed):
    assert trusted_image(image, r"C:\Program Files\GuLuNote") is allowed


@pytest.mark.skipif(os.name != "nt", reason="Native Windows AppContainer and firewall boundary")
def test_native_callback_private_file_denial_and_outbound_denial(tmp_path):
    from app.codex_bridge.protocol import CodexProcess, BridgeError
    from app.desktop.sandbox import SandboxedProcess
    from app.desktop.isolation_host import callback_owner
    from app.platform.files import restrict_private_path

    binary = os.getenv("GULUNOTE_WINDOWS_CODEX_BINARY")
    if not binary:
        pytest.skip("Set GULUNOTE_WINDOWS_CODEX_BINARY to the installed binary with the helper running")
    import ctypes

    if not ctypes.WinDLL("shell32").IsUserAnAdmin():
        status = Path(binary).resolve().parents[4] / "isolation-host/status.json"
        assert json.loads(status.read_text(encoding="utf-8"))["ready"]
        with pytest.raises(PermissionError):
            descriptor = os.open(status, os.O_WRONLY)
            os.close(descriptor)
    private = tmp_path / "private.txt"
    private.write_text("PRIVATE_BOUNDARY_CANARY")
    restrict_private_path(private)
    auth, work = tmp_path / "auth", tmp_path / "work"
    client = CodexProcess(auth, binary=binary, work=str(work))
    listener = socket.socket()
    try:
        assert not client.status()["authenticated"]
        # Another provider must initialize while the first remains alive. The
        # callback helper follows the port owner instead of blocking other SIDs.
        other = CodexProcess(tmp_path / "other-auth", binary=binary, work=str(tmp_path / "other-work"))
        try:
            assert not other.status()["authenticated"]
            assert other.start_browser_login(str(uuid4()))["state"] == "pending"
            assert other.cancel_login()["cancelled"]
        finally:
            other.close()
        (auth / "allowed.txt").write_text("ALLOWED_BOUNDARY_CANARY")
        login = client.start_browser_login(str(uuid4()))
        assert login["state"] == "pending"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with pytest.raises(urllib.error.HTTPError) as invalid:
            opener.open("http://127.0.0.1:1455/auth/callback?state=invalid-native-state", timeout=5)
        assert invalid.value.code == 400
        assert client.cancel_login()["cancelled"]
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        code = f"""import socket,json
from pathlib import Path
p=Path({str(auth)!r})
r={{'canonicalize':p.resolve().is_dir(),'allowed':(p/'allowed.txt').read_text()=='ALLOWED_BOUNDARY_CANARY'}}
try:
 Path({str(private)!r}).read_text();r['private_denied']=False
except PermissionError:r['private_denied']=True
s=socket.socket();s.settimeout(2);r['outbound_denied']=s.connect_ex(('127.0.0.1',{port}))!=0
print(json.dumps(r),flush=True)
"""
        env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR", "SystemDrive", "USERPROFILE", "LOCALAPPDATA")}
        env.update(PATH=os.environ["WINDIR"] + r"\System32", TEMP=str(auth / "tmp"), TMP=str(auth / "tmp"))
        child = SandboxedProcess([sys.executable, "-I", "-S", "-c", code], directory=auth, work=work, env=env)
        try:
            child.stdin.close()
            output = child.stdout.read()
            exit_code = child.wait(timeout=10)
            assert exit_code == 0, f"AppContainer Python exited with {exit_code:#x}"
            assert json.loads(output) == {
                "canonicalize": True,
                "allowed": True,
                "private_denied": True,
                "outbound_denied": True,
            }
        finally:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=3)
            child.stdout.close()
            child.release()
        # A foreign listener must produce a clear error, without being killed.
        import time

        for _ in range(50):
            if callback_owner() != client.proc.pid:
                break
            time.sleep(0.1)
        with socket.socket() as occupied:
            occupied.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            occupied.bind(("127.0.0.1", 1455))
            occupied.listen()
            with pytest.raises(BridgeError, match="CODEX_CALLBACK_BUSY"):
                client.start_browser_login(str(uuid4()))
            assert callback_owner() == os.getpid()
        # Browsers resolve localhost to IPv6 as well. A foreign ::1 listener
        # must be rejected before producing an OAuth URL for another process.
        with socket.socket(socket.AF_INET6) as occupied:
            occupied.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            occupied.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            occupied.bind(("::1", 1455))
            occupied.listen()
            with pytest.raises(BridgeError, match="CODEX_CALLBACK_BUSY"):
                client.start_browser_login(str(uuid4()))
            assert callback_owner() == os.getpid()
    finally:
        listener.close()
        client.close()
        client.close()
    assert client.proc.poll() is not None


@pytest.mark.skipif(os.name != "nt", reason="Native Windows data-directory ACLs")
def test_config_reload_keeps_existing_container_metadata_access(tmp_path):
    import win32security as security
    from app.desktop.config import DesktopConfig
    from app.desktop.sandbox import _grant

    config = DesktopConfig(tmp_path / "private-data", tmp_path / "bundle")
    sid = security.ConvertStringSidToSid("S-1-15-2-12345-23456-34567-45678-56789-67890-78901")
    _grant(config.root, sid, traverse=True)

    def grants():
        acl = security.GetNamedSecurityInfo(str(config.root), security.SE_FILE_OBJECT,
                                          security.DACL_SECURITY_INFORMATION).GetSecurityDescriptorDacl()
        return [acl.GetAce(i) for i in range(acl.GetAceCount()) if acl.GetAce(i)[2] == sid]

    before = grants()
    assert before and all(ace[0][1] == 0 for ace in before)
    DesktopConfig(config.root, config.bundle)
    assert grants() == before, "Status checks and duplicate launches must not revoke a running sandbox's metadata access"
