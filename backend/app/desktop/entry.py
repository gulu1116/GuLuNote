"""Console/GUI entry points for the installed native application."""

import argparse
import json
import sys


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "_run":
        from .roles import main as role_main

        if sys.argv[2:3] == ["backup"]:
            # Only the existing service backup, preview and recovery calls.
            actions = {"backup": 5, "restore": 5, "upgrade": 4, "recover": 4}
            if (len(sys.argv) < 4 or actions.get(sys.argv[3]) != len(sys.argv)
                    or sys.argv[-1].startswith("-")):
                raise SystemExit("请使用本机离线维护入口")
        if sys.argv[2:3] == ["migrate"] and len(sys.argv) != 3:
            raise SystemExit("请使用本机新建入口")
        return role_main(sys.argv[2:])
    if sys.argv[1:2] == ["maintenance"]:
        from .offline import main as maintenance

        return maintenance(sys.argv[2:])
    parser = argparse.ArgumentParser(description="GuLuNote 本机服务与维护。退出服务后运行 maintenance 进入离线维护。")
    parser.add_argument("command", nargs="?", default="gui", choices=["gui", "start", "status", "doctor", "stop", "backup", "restore", "rollback"])
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--output")
    parser.add_argument("--input")
    parser.add_argument("--replace-existing", action="store_true")
    args = parser.parse_args()
    if args.command == "gui":
        from .ui import main as ui_main

        return ui_main()
    from .config import DesktopConfig
    from .lifecycle import Lifecycle, request, state

    config = DesktopConfig()
    if args.command == "start":
        return Lifecycle(config).run(browser=not args.no_browser)
    if args.command == "status":
        value = state(config)
    elif args.command == "doctor":
        if args.output:
            from .diagnostics import export

            value = export(config, args.output)
        else:
            value = {"runtime": state(config), "bundle": str(config.bundle), "data": str(config.root),
                     "files": {name: (config.bundle / name).exists() for name in ["front/dist/index.html", "mysql/bin/mysqld.exe", "codex/codex.exe", "playwright", "backend/migrations"]}}
    elif args.command == "rollback":
        from .upgrade import rollback

        value = rollback(config)
    elif args.command in {"backup", "restore"}:
        path = args.output if args.command == "backup" else args.input
        if not path:
            parser.error("请指定 --output 或 --input 路径")
        value = request(config, args.command, path=path, replace=args.replace_existing)
    else:
        value = request(config, args.command)
    print(json.dumps(value, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(1)
