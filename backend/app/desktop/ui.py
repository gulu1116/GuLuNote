"""Small native control window; the existing web application remains the editor."""

import json
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
import traceback

from app.desktop.config import DesktopConfig
from app.desktop.lifecycle import Lifecycle, request, state


def main():
    config = DesktopConfig()
    import os

    if os.name == "nt":
        import ctypes

        add_font = ctypes.WinDLL("gdi32").AddFontResourceExW
        add_font.argtypes = [ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_void_p]
        add_font(str(config.bundle / "front/dist/assets/fonts/NotoSansSC-VF.ttf"), 0x10, None)
    root = tk.Tk()
    from tkinter import font

    if "Noto Sans SC" in font.families(root):
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont"):
            font.nametofont(name).configure(family="Noto Sans SC", size=10)
    root.title("GuLuNote")
    root.geometry("520x350")
    root.minsize(480, 300)
    status = tk.StringVar(value="正在启动 GuLuNote…")
    ttk.Label(root, text="GuLuNote", font=("Segoe UI", 20)).pack(pady=(20, 12))
    ttk.Label(root, textvariable=status, wraplength=480).pack(padx=16, pady=8)
    actions = queue.Queue()
    lifecycle = Lifecycle(config, actions.put)
    errors = queue.Queue()

    def background(operation, success=None):
        def run():
            try:
                result = operation()
                if success:
                    actions.put((success, result))
            except Exception as exc:
                (config.root / "logs/desktop-error.log").write_text(traceback.format_exc(), encoding="utf-8")
                errors.put(str(exc))
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        return thread

    def backup():
        if not messagebox.askokcancel("创建完整备份", "请先确认网页显示保存成功。浏览器未同步草稿不包含在完整备份内。"):
            return
        path = filedialog.asksaveasfilename(title="保存完整备份", defaultextension=".zip", filetypes=[("GuLuNote 备份", "*.zip")])
        if path:
            background(lambda: request(config, "backup", path=path), lambda _: messagebox.showinfo("备份完成", path))

    def restore():
        path = filedialog.askopenfilename(title="选择完整备份", filetypes=[("GuLuNote 备份", "*.zip")])
        if not path:
            return

        def preview_ready(value):
            counts = value["preview"].get("counts", {})
            if messagebox.askokcancel("确认恢复", f"来源：{path}\n笔记记录：{counts.get('notes', '未知')}\n\n将替换当前知识库；先自动保存当前备份。API 密钥和 Codex 需重新连接。未同步草稿请先取出。"):
                background(lambda: request(config, "restore", path=path, replace=True), lambda _: messagebox.showinfo("恢复完成", "知识库已恢复，请刷新网页并检查本机草稿。"))
        background(lambda: request(config, "restore", path=path), preview_ready)

    def connection():
        from app.desktop.lan import configure, firewall

        host = simpledialog.askstring("局域网访问", "输入这台电脑的局域网 IP 或域名：", parent=root)
        if not host:
            return
        use_cert = messagebox.askyesno("HTTPS 证书", "是否导入已有证书？选择“否”将生成本机证书，手机首次使用需手工信任。")
        cert = filedialog.askopenfilename(title="选择 PEM 证书") if use_cert else None
        key = filedialog.askopenfilename(title="选择 PEM 私钥") if cert else None
        if use_cert and not (cert and key):
            return

        def setup():
            info = configure(config, host.strip(), cert, key)
            firewall(config, True)
            request(config, "reload_connection")
            return info

        background(setup, lambda result: messagebox.showinfo("连接配置已保存", f"{result['url']}\n公开证书：{result['certificate']}\nSHA-256：{result['fingerprint']}\n\n请在网页设置中启用局域网访问，并在手机上核对指纹、信任证书。"))

    def diagnostics():
        current = state(config)
        if messagebox.askyesno("本机诊断", json.dumps(current, ensure_ascii=False, indent=2) + "\n\n是否导出诊断状态？导出内容不包含笔记、账号、密钥或原始日志。"):
            path = filedialog.asksaveasfilename(title="导出诊断状态", defaultextension=".zip", filetypes=[("诊断文件", "*.zip")])
            if path:
                from app.desktop.diagnostics import export

                background(lambda: export(config, path), lambda _: messagebox.showinfo("诊断已导出", path))

    def repair():
        if service_thread.is_alive():
            messagebox.showinfo("修复程序", "请先在本机窗口退出 GuLuNote，再运行原安装包。启动失败并完成清理后，也可在此选择安装包修复。")
            return
        path = filedialog.askopenfilename(title="选择可信来源的 GuLuNote 安装包", filetypes=[("Windows 安装包", "*.exe")])
        if path:
            os.startfile(path, "runas")
            if tray:
                tray.stop()
            root.destroy()

    def stop():
        if not service_thread.is_alive():
            if tray:
                tray.stop()
            root.destroy()
            return
        if not messagebox.askokcancel("退出 GuLuNote", "请确认笔记已保存。退出将停止本机服务和正在运行的后台任务。"):
            return
        background(lambda: request(config, "stop"))

    def retry():
        nonlocal lifecycle, service_thread
        if service_thread.is_alive():
            messagebox.showinfo("GuLuNote", "服务正在运行或启动中，请查看当前状态。")
            return
        lifecycle = Lifecycle(config, actions.put)
        service_thread = background(lifecycle.run)

    grid = ttk.Frame(root)
    grid.pack(padx=12, pady=16)
    for i, (text, callback) in enumerate([
        ("打开笔记", lambda: background(lambda: request(config, "open"))),
        ("创建完整备份", backup), ("从备份恢复", restore),
        ("连接与访问", connection), ("本机诊断", diagnostics), ("退出", stop),
        ("重新启动", retry), ("修复程序", repair),
    ]):
        ttk.Button(grid, text=text, command=callback, width=19).grid(row=i // 3, column=i % 3, padx=4, pady=5)

    def show():
        root.deiconify()
        root.lift()

    tray = None
    try:
        import pystray
        from PIL import Image, ImageDraw

        image = Image.new("RGB", (64, 64), "#265b42")
        ImageDraw.Draw(image).text((19, 17), "G", fill="white", stroke_width=2)
        tray = pystray.Icon("GuLuNote", image, "GuLuNote", pystray.Menu(
            pystray.MenuItem("打开笔记", lambda: background(lambda: request(config, "open")), default=True),
            pystray.MenuItem("备份与恢复", lambda: actions.put("show")),
            pystray.MenuItem("连接与访问", lambda: actions.put("open_connection")),
            pystray.MenuItem("诊断", lambda: actions.put("open_diagnostics")),
            pystray.MenuItem("退出", lambda: actions.put("stop")),
        ))
        threading.Thread(target=tray.run, daemon=True).start()
        root.protocol("WM_DELETE_WINDOW", root.withdraw)
    except Exception:
        root.protocol("WM_DELETE_WINDOW", stop)

    service_thread = background(lifecycle.run)

    def tick():
        value = state(config)
        labels = {"starting": "正在启动", "running": "已运行", "maintenance": "维护中", "stopping": "正在停止", "stopped": "已停止", "failed": "启动失败"}
        phases = {"checking installation": "正在检查程序文件", "database": "正在准备本机知识库", "services": "正在启动笔记和后台任务"}
        phase = phases.get(value.get("phase"), "")
        status.set(f"{labels.get(value['state'], value['state'])}  {phase}\n{config.url}")
        while not actions.empty():
            action = actions.get_nowait()
            if isinstance(action, tuple):
                action[0](action[1])
            else:
                if action == "duplicate":
                    if tray:
                        tray.stop()
                    root.destroy()
                    return
                show()
                {"open_backup": backup, "open_restore": restore, "open_connection": connection,
                 "open_diagnostics": diagnostics, "stop": stop, "show": lambda: None}.get(action, lambda: None)()
        while not errors.empty():
            show()
            messagebox.showerror("GuLuNote", errors.get_nowait())
        if value["state"] == "stopped" and not lifecycle.running:
            if tray:
                tray.stop()
            root.destroy()
            return
        root.after(500, tick)
    root.after(500, tick)
    root.mainloop()
