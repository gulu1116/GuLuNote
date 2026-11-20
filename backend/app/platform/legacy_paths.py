"""ASCII directory names for vendor executables that still decode argv as ANSI."""

import hashlib
import os
from pathlib import Path
from uuid import UUID

from app.platform.files import restrict_private_path


def directory(path, installation_id):
    path = Path(path).resolve(strict=True)
    if os.name != "nt" or str(path).isascii():
        return path
    import win32api

    try:
        short = Path(win32api.GetShortPathName(str(path)))
        if str(short).isascii():
            return short
    except OSError:
        pass
    # Do not require changing the volume's 8.3-name policy. A private junction
    # preserves the original user-data location and works without Developer Mode.
    import _winapi

    common = Path(os.environ["PROGRAMDATA"])
    if not str(common).isascii():
        common = Path(win32api.GetShortPathName(str(common)))
    if not str(common).isascii():
        raise RuntimeError("Windows 公共程序目录无法提供兼容路径，原数据已保留")
    root = common / ("GuLuNoteRuntime-" + str(UUID(installation_id)))
    root.mkdir(exist_ok=True)
    restrict_private_path(root)
    alias = root / hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:16]
    if not os.path.lexists(alias):
        _winapi.CreateJunction(str(path), str(alias))
    if not alias.is_junction() or alias.resolve(strict=True) != path:
        raise RuntimeError("数据库兼容路径与原目录不一致，未覆盖已有文件")
    return alias
