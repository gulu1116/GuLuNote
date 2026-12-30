from dataclasses import dataclass
from pathlib import Path
import os


def data_root():
    return Path(os.getenv("GULUNOTE_DATA_ROOT", "./data")).resolve()


@dataclass(frozen=True)
class Config:
    db_url: str
    root: Path
    mode: str
    hosts: tuple[str, ...]
    origins: tuple[str, ...]
    front: Path

    @classmethod
    def load(cls):
        url = os.environ.get("GULUNOTE_DB_URL", "")
        if not url and os.getenv("GULUNOTE_DB_HOST"):
            from sqlalchemy.engine import URL

            url = URL.create(
                "mysql+pymysql",
                username=os.getenv("GULUNOTE_DB_USER", "gulunote"),
                password=os.environ["GULUNOTE_DB_PASSWORD"],
                host=os.environ["GULUNOTE_DB_HOST"],
                database=os.getenv("GULUNOTE_DB_NAME", "gulunote"),
                query={"charset": "utf8mb4"},
            ).render_as_string(hide_password=False)
        if not url.startswith("mysql+pymysql://"):
            raise ValueError("请设置 GULUNOTE_DB_URL，必须使用 MySQL + PyMySQL")
        mode = os.getenv("GULUNOTE_MODE", "real")
        if mode not in {"real", "demo", "test"}:
            raise ValueError("GULUNOTE_MODE 必须为 real/demo/test")
        root = data_root()
        hosts = tuple(os.getenv("GULUNOTE_HOSTS", "localhost,127.0.0.1").split(","))
        if mode == "test":
            hosts += ("testserver",)
        return cls(
            url,
            root,
            mode,
            hosts,
            tuple(
                os.getenv(
                    "GULUNOTE_ORIGINS",
                    "http://127.0.0.1:8000,http://localhost:8000,http://127.0.0.1:4173,http://localhost:4173",
                ).split(",")
            ),
            Path(os.getenv("GULUNOTE_FRONT_DIST", "./front/dist")).resolve(),
        )

    def prepare(self):
        for name in [
            "attachments",
            "thumbnails",
            "staging",
            "exports",
            "backups",
            "cache",
            "logs",
            "runtime",
            "secrets",
        ]:
            (self.root / name).mkdir(parents=True, exist_ok=True, mode=0o700)
