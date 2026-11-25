"""Generate or import LAN TLS material without editing environment files."""

from datetime import datetime, timedelta, timezone
import ipaddress
import os
from pathlib import Path
import subprocess

from app.platform.files import durable_write


def configure(config, host, cert=None, key=None):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        if not host or len(host) > 253 or any(c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-." for c in host):
            raise ValueError("请输入有效的局域网 IP 或域名") from None
        san = x509.DNSName(host)
    else:
        if not ip.is_private or ip.is_loopback or ip.is_unspecified:
            raise ValueError("请选择当前局域网的实际 IP 地址")
        san = x509.IPAddress(ip)
    directory = config.root / "secrets/lan"
    directory.mkdir(parents=True, exist_ok=True)
    if cert and key:
        cert_bytes, key_bytes = Path(cert).read_bytes(), Path(key).read_bytes()
        leaf = x509.load_pem_x509_certificate(cert_bytes)
        private = serialization.load_pem_private_key(key_bytes, password=None)
        if private.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo) != leaf.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo):
            raise ValueError("证书与私钥不匹配")
        names = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        if san not in names or not leaf.not_valid_before_utc <= datetime.now(timezone.utc) < leaf.not_valid_after_utc:
            raise ValueError("证书地址或有效期不匹配")
    else:
        private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        now = datetime.now(timezone.utc)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"GuLuNote {host}")])
        leaf = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(private.public_key())
                .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=5))
                .not_valid_after(now + timedelta(days=365))
                .add_extension(x509.SubjectAlternativeName([san]), critical=False)
                .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
                .sign(private, hashes.SHA256()))
        cert_bytes = leaf.public_bytes(serialization.Encoding.PEM)
        key_bytes = private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    durable_write(directory / "server.crt", cert_bytes)
    durable_write(directory / "server.key", key_bytes)
    public = config.root / "GuLuNote-LAN-certificate.crt"
    durable_write(public, cert_bytes)
    config.values.update(tls_cert=str(directory / "server.crt"), tls_key=str(directory / "server.key"),
                         lan_hosts=[host], lan_origins=[f"https://{host}:8443"], lan_port=8443)
    config.save()
    return {"url": f"https://{host}:8443", "certificate": str(public), "fingerprint": leaf.fingerprint(hashes.SHA256()).hex()}


def firewall(config, enable):
    """One OS authorization for this program/port/local subnet; reuse a valid grant."""
    if os.name != "nt":
        raise RuntimeError("Windows firewall helper requires Windows")
    import win32con
    import win32event
    import win32process
    import win32api
    from win32com.shell import shell, shellcon
    from win32com.client import Dispatch
    from app.platform.processes import runtime_command

    name = "GuLuNote-" + config.values["installation_id"]
    program = str(Path(runtime_command("api-lan")[0]).resolve())
    if not Path(program).is_file():
        raise RuntimeError("应用程序缺失，请先修复安装")
    port = str(config.values["http_port"])
    existing = None
    try:
        existing = Dispatch("HNetCfg.FwPolicy2").Rules.Item(name)
    except Exception:
        pass
    if not enable and existing is None:
        return
    if enable and existing is not None:
        if (existing.Enabled and existing.Direction == 1 and existing.Action == 1
                and existing.Protocol == 6 and str(existing.LocalPorts) == port
                and str(existing.RemoteAddresses).lower() == "localsubnet"
                and existing.Profiles == 0x7FFFFFFF
                and str(existing.ApplicationName).lower() == program.lower()):
            return
    if enable:
        # The user explicitly enables LAN sharing; never change the OS network profile.
        fields = ["enable=yes", "dir=in", "action=allow", "protocol=TCP", f"localport={port}",
                  "profile=any", "remoteip=LocalSubnet", f"program={program}"]
        params = (["advfirewall", "firewall", "set", "rule", f"name={name}", "new", *fields]
                  if existing is not None else
                  ["advfirewall", "firewall", "add", "rule", f"name={name}", *fields])
    else:
        params = ["advfirewall", "firewall", "delete", "rule", f"name={name}"]
    result = shell.ShellExecuteEx(fMask=shellcon.SEE_MASK_NOCLOSEPROCESS, lpVerb="runas",
                                lpFile="netsh.exe", lpParameters=subprocess.list2cmdline(params),
                                nShow=win32con.SW_HIDE)
    handle = result["hProcess"]
    try:
        if win32event.WaitForSingleObject(handle, 60_000) == win32event.WAIT_TIMEOUT:
            win32process.TerminateProcess(handle, 1)
            raise RuntimeError("系统授权超时，请重新开启并在电脑本机确认")
        if win32process.GetExitCodeProcess(handle) != 0:
            raise RuntimeError("系统未允许局域网访问，请检查本机授权或组织网络策略")
    finally:
        win32api.CloseHandle(handle)
