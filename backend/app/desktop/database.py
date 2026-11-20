"""Own one private MySQL process, without registering or changing system services."""

import json
import os
import re
import subprocess
import time

from app.infrastructure.runtime_gate import atomic_json
from app.platform.files import durable_write, durable_replace, restrict_private_path
from app.platform.legacy_paths import directory as legacy_directory


class PrivateMySQL:
    def __init__(self, config, processes):
        self.config = config
        self.processes = processes
        self.base = config.bundle / "mysql"
        self.root = config.root / "mysql"
        self.data = self.root / "data"
        self.options = self.root / "my.ini"
        self.journal = self.root / "initialization.json"
        self.process = None
        self.log = None

    def connect(self, *, password=None, database=None):
        import pymysql
        from pymysql.constants import CLIENT

        return pymysql.connect(
            host="127.0.0.1", port=self.config.values["mysql_port"], user="root",
            password=self.config.credentials()["root"] if password is None else password,
            database=database, charset="utf8mb4", connect_timeout=3,
            client_flag=CLIENT.HANDLE_EXPIRED_PASSWORDS, autocommit=True,
        )

    def rotate_initial_password(self, temporary):
        """The official client can connect in MySQL's expired-password mode.

        PyMySQL sends SET NAMES before returning a connection, which MySQL
        correctly refuses until its generated initial password is changed.
        Neither password is placed on the process command line or in a file.
        """
        from pymysql.converters import escape_string

        password = escape_string(self.config.credentials()["root"])
        result = self.processes.run(
            [str(self.runtime_base / "bin/mysql.exe"), "--no-defaults", "--protocol=TCP",
             "--host=127.0.0.1", f"--port={self.config.values['mysql_port']}",
             "--user=root", "--connect-expired-password", "--connect-timeout=3",
             "--ssl-mode=REQUIRED", "--batch", "--skip-column-names"],
            input=f"ALTER USER 'root'@'localhost' IDENTIFIED BY '{password}';\n".encode("utf-8"),
            env={**os.environ, "MYSQL_PWD": temporary},
            capture_output=True, timeout=15, creationflags=0x08000000,
        )
        return result.returncode == 0

    def start(self):
        if not (self.base / "bin/mysqld.exe").is_file():
            raise RuntimeError("安装内容缺少 MySQL，请使用完整安装包修复")
        self.runtime_base = legacy_directory(self.base, self.config.values["installation_id"])
        runtime_root = legacy_directory(self.root, self.config.values["installation_id"])
        runtime_options = runtime_root / "my.ini"
        (self.root / "tmp").mkdir(exist_ok=True)
        settings = dict(
            basedir=self.runtime_base.as_posix(), datadir=(runtime_root / "data").as_posix(),
            port=str(self.config.values["mysql_port"]), **{
                "bind-address": "127.0.0.1", "mysqlx": "0", "lower_case_table_names": "1",
                "character-set-server": "utf8mb4", "collation-server": "utf8mb4_0900_bin",
                "ngram_token_size": "2", "innodb_ft_enable_stopword": "OFF",
                "log-error": (runtime_root / "server.log").as_posix(),
                "tmpdir": (runtime_root / "tmp").as_posix(),
            },
        )
        content = "[mysqld]\n" + "".join(f'{k}="{v}"\n' for k, v in settings.items())
        durable_write(self.options, content.encode())
        state = json.loads(self.journal.read_text(encoding="utf-8")) if self.journal.exists() else {}
        initial = self.root / "initialize.log"
        self.config.credentials()  # Commit recoverable, protected credentials first.
        if not (self.data / "mysql").exists():
            if self.data.exists() and any(self.data.iterdir()):
                raise RuntimeError("数据库初始化曾中断，原文件已保留；请导出诊断，不要删除数据")
            atomic_json(self.journal, {"phase": "initializing"})
            staging = self.root / "initializing-data"
            if staging.exists():
                from uuid import uuid4

                staging.rename(self.root / ("interrupted-initialization-" + uuid4().hex))
            with initial.open("wb") as log:
                restrict_private_path(initial)
                self.processes.run(
                    [str(self.runtime_base / "bin/mysqld.exe"), f"--defaults-file={runtime_options}", "--initialize", f"--datadir={runtime_root / 'initializing-data'}", "--console"],
                    stdout=log, stderr=subprocess.STDOUT, timeout=180, check=True,
                    creationflags=0x08000000,
                )
            if not (staging / "mysql").is_dir():
                raise RuntimeError("MySQL 未生成初始化数据，请查看本机诊断；原数据已保留")
            if self.data.exists():
                self.data.rmdir()  # Only the previously checked empty directory.
            durable_replace(staging, self.data)
            atomic_json(self.journal, {"phase": "database_initialized"})
        self.log = (self.root / "process.log").open("ab")
        self.process = self.processes.popen(
            [str(self.runtime_base / "bin/mysqld.exe"), f"--defaults-file={runtime_options}", "--console"],
            stdout=self.log, stderr=subprocess.STDOUT, creationflags=0x08000000,
        )
        deadline = time.monotonic() + 90
        temporary = None
        for candidate in (initial, self.root / "server.log"):
            if candidate.exists():
                match = re.search(r"temporary password[^\r\n]*root@localhost: (\S+)", candidate.read_text(encoding="utf-8", errors="replace"))
                if match:
                    temporary = match.group(1)
        connection = None
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError("专用 MySQL 启动失败，请查看本机诊断")
            try:
                connection = self.connect()
            except Exception:
                connection = None
                if temporary and self.rotate_initial_password(temporary):
                    temporary = None
            if connection:
                break
            time.sleep(0.5)
        if not connection:
            raise RuntimeError("专用 MySQL 未就绪，凭据与数据已保留")
        with connection:
            with connection.cursor() as cursor:
                if state.get("phase") != "ready":
                    cursor.execute("CREATE DATABASE IF NOT EXISTS gulunote CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin")
                    cursor.execute("CREATE USER IF NOT EXISTS 'gulunote'@'localhost' IDENTIFIED BY %s", (self.config.credentials()["app"],))
                    cursor.execute("ALTER USER 'gulunote'@'localhost' IDENTIFIED BY %s", (self.config.credentials()["app"],))
                    cursor.execute("GRANT ALL PRIVILEGES ON gulunote.* TO 'gulunote'@'localhost'")
                    cursor.execute("GRANT ALL PRIVILEGES ON `gulunote\\_restore\\_%`.* TO 'gulunote'@'localhost'")
                cursor.execute("SELECT VERSION(), @@ngram_token_size, @@innodb_ft_enable_stopword, @@lower_case_table_names")
                version, ngram, stopwords, case = cursor.fetchone()
                if version.split("-", 1)[0] != "8.4.6" or (ngram, stopwords, case) != (2, 0, 1):
                    raise RuntimeError("数据库版本或检索参数与安装包不匹配")
        atomic_json(self.journal, {"phase": "ready"})
        initial.unlink(missing_ok=True)
        # The regular error log may contain initialization output. Rotate away
        # only the initialization log after the first successful credential change.

    def stop(self):
        if self.process and self.process.poll() is None:
            try:
                with self.connect() as connection:
                    with connection.cursor() as cursor:
                        cursor.execute("SHUTDOWN")
            except Exception:
                pass
            try:
                self.process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self.process.terminate()
                self.process.wait(timeout=10)
        if self.log:
            self.log.close()
