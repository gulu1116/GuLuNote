"""Run the backend suite on Windows with a new private MySQL and an empty test root."""

import argparse
import os
from pathlib import Path
import sys
from xml.etree import ElementTree

import pytest
from sqlalchemy.engine import URL

from app.desktop.config import DesktopConfig
from app.desktop.database import PrivateMySQL
from app.desktop.roles import migrate
from app.platform.processes import ProcessTree


def main(bundle, output):
    if sys.platform != "win32":
        raise RuntimeError("Use a disposable Windows installation")
    output.mkdir(parents=True, exist_ok=False)
    config = DesktopConfig(output / "test" / "GuLuNote", bundle)
    mysql = PrivateMySQL(config, ProcessTree())
    results = output / "tests.xml"
    try:
        mysql.start(initialize_empty=True)
        with mysql.connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                "CREATE DATABASE gulunote_test_windows CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin"
            )
        url = URL.create(
            "mysql+pymysql", host="127.0.0.1", port=config.values["mysql_port"],
            username="root", password=config.credentials()["root"],
            database="gulunote_test_windows", query={"charset": "utf8mb4"},
        )
        os.environ.update(
            GULUNOTE_MODE="test", GULUNOTE_DATA_ROOT=str(config.library),
            GULUNOTE_DB_URL=url.render_as_string(hide_password=False),
            GULUNOTE_WINDOWS_CODEX_BINARY=str(bundle / "codex" / "codex.exe"),
            GULUNOTE_FRONT_DIST=str(bundle / "front" / "dist"),
            PLAYWRIGHT_BROWSERS_PATH=str(bundle / "playwright"),
        )
        migrate(initialize_empty=True)
        code = pytest.main(
            ["-q", "-rs", "--tb=short", "--show-capture=no", "--junitxml", str(results), "tests"],
        )
        if code:
            return code
        for case in ElementTree.parse(results).iter("testcase"):
            if case.find("skipped") is None:
                continue
            # The socket and the synthetic Codex endpoint require Linux loopback.
            if not case.get("name").startswith((
                "test_native_codex_custom_directory_and_explicit_socket",
                "test_real_codex_restricted_tools_and_text_completion[",
            )):
                raise RuntimeError(f"Unexpected skip: {case.get('name')}")
        return 0
    finally:
        mysql.stop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    raise SystemExit(main(args.bundle.resolve(), args.output.resolve()))
