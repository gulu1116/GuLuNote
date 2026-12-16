"""Own one private MySQL process, without registering or changing system services."""

from contextlib import contextmanager
import json
import secrets
import os
import re
import subprocess
import time
from uuid import uuid4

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

    @staticmethod
    def grant(cursor, schema):
        # 仅允许本控制器生成的精确库名，不授通配符权限。
        if not re.fullmatch("gulunote(?:[a-f0-9]{32})?", schema):
            raise ValueError("无效的本机库名")
        cursor.execute(
            "GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, DROP, REFERENCES "
            f"ON `{schema}`.* TO 'gulunote'@'localhost'"
        )

    def allocate(self, server_uuid):
        schema = "gulunote" + uuid4().hex
        with self.connect() as connection, connection.cursor() as cursor:
            cursor.execute("SELECT @@server_uuid, @@datadir")
            server, directory = cursor.fetchone()
            if server != server_uuid or not self.data.samefile(directory):
                raise RuntimeError("预览与本机数据库不一致")
            cursor.execute(f"CREATE DATABASE `{schema}` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin")
            self.grant(cursor, schema)
        return schema

    @contextmanager
    def trial_credentials(self, engine, *, create):
        name = engine.url.database
        if not re.fullmatch("gulunote[a-f0-9]{32}", name):
            raise RuntimeError("未知的试恢复库")
        user = "gltrial" + uuid4().hex[:20]
        password = secrets.token_hex(32)
        grants = "SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, DROP, REFERENCES" if create else "SELECT"
        with self.connect() as admin, admin.cursor() as cursor:
            cursor.execute("SELECT @@datadir, @@server_uuid")
            directory, server = cursor.fetchone()
            with engine.connect() as conn:
                if not self.data.samefile(directory) or conn.exec_driver_sql(
                    "SELECT DATABASE(), @@server_uuid"
                ).one() != (name, server):
                    raise RuntimeError("试恢复库身份不符")
            cursor.execute("CREATE USER %s@'localhost' IDENTIFIED BY %s", (user, password))
            try:
                cursor.execute(f"GRANT {grants} ON `{name}`.* TO %s@'localhost'", (user,))
                cursor.execute("SHOW GRANTS FOR %s@'localhost'", (user,))
                rows = [row[0] for row in cursor.fetchall()]
                if (len(rows) != 2 or not any(row.startswith("GRANT USAGE ON *.* ") for row in rows)
                        or not any(f" ON `{name}`.* " in row for row in rows)):
                    raise RuntimeError("试恢复账号权限不符")
                yield engine.url.set(username=user, password=password).render_as_string(hide_password=False)
            finally:
                cursor.execute("DROP USER %s@'localhost'", (user,))

    def start(self, *, initialize_empty=False):
        state = json.loads(self.journal.read_text(encoding="utf-8")) if self.journal.exists() else {}
        secrets = self.config.root / "secrets/database.dpapi"
        if initialize_empty:
            if (any(self.root.iterdir()) or secrets.exists() or self.config.values.get("active_version")
                    or any(self.config.library.iterdir())):
                raise RuntimeError("检测到原有资料或初始化记录，不能新建，请保留现场并核对安装。")
        elif not (state.get("phase") == "ready" and secrets.is_file() and (self.data / "mysql").is_dir()):
            raise RuntimeError("私库尚未就绪。新用户请从开始菜单打开 GuLuNote Maintenance 明确新建。")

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
        initial = self.root / "initialize.log"
        self.config.credentials()  # Commit recoverable, protected credentials first.
        if initialize_empty:
            if self.data.exists() or (self.root / "initializing-data").exists():
                raise RuntimeError("数据库初始化曾中断，原文件已保留；请导出诊断，不要删除数据")
            atomic_json(self.journal, {"phase": "initializing"})
            staging = self.root / "initializing-data"
            with initial.open("wb") as log:
                restrict_private_path(initial)
                self.processes.run(
                    [str(self.runtime_base / "bin/mysqld.exe"), f"--defaults-file={runtime_options}", "--initialize", f"--datadir={runtime_root / 'initializing-data'}", "--console"],
                    stdout=log, stderr=subprocess.STDOUT, timeout=180, check=True,
                    creationflags=0x08000000,
                )
            if not (staging / "mysql").is_dir():
                raise RuntimeError("MySQL 未生成初始化数据，请查看本机诊断；原数据已保留")
            durable_replace(staging, self.data)
            atomic_json(self.journal, {"phase": "database_initialized"})
        self.log = (self.root / "process.log").open("ab")
        self.process = self.processes.popen(
            [str(self.runtime_base / "bin/mysqld.exe"), f"--defaults-file={runtime_options}", "--console"],
            stdout=self.log, stderr=subprocess.STDOUT, creationflags=0x08000000,
        )
        deadline = time.monotonic() + 90
        temporary = None
        for candidate in (initial, self.root / "server.log") if initialize_empty else ():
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
                cursor.execute("SELECT @@datadir")
                if not self.data.samefile(cursor.fetchone()[0]):
                    raise RuntimeError("本机 MySQL 目录不一致")
                if initialize_empty:
                    cursor.execute("CREATE DATABASE gulunote CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin")
                    cursor.execute("CREATE USER IF NOT EXISTS 'gulunote'@'localhost' IDENTIFIED BY %s", (self.config.credentials()["app"],))
                    cursor.execute("ALTER USER 'gulunote'@'localhost' IDENTIFIED BY %s", (self.config.credentials()["app"],))
                    self.grant(cursor, "gulunote")
                cursor.execute("SELECT VERSION(), @@ngram_token_size, @@innodb_ft_enable_stopword, @@lower_case_table_names")
                version, ngram, stopwords, case = cursor.fetchone()
                if version.split("-", 1)[0] != "8.4.6" or (ngram, stopwords, case) != (2, 0, 1):
                    raise RuntimeError("数据库版本或检索参数与安装包不匹配")
        if initialize_empty:
            atomic_json(self.journal, {"phase": "ready"})
            initial.unlink(missing_ok=True)
        # The regular error log may contain initialization output. Rotate away
        # only the initialization log after the first successful credential change.

    def stop(self):
        if self.process and self.process.poll() is None:
            try:
                with self.connect() as connection:
                    with connection.cursor() as cursor:
                        cursor.execute("SELECT @@datadir")
                        if self.data.samefile(cursor.fetchone()[0]):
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
