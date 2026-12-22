"""Local viewer for P8. Requires tkinter, Paramiko and the existing project host pin."""
import logging
from pathlib import Path
import select
import socketserver
from threading import Thread
import tkinter as tk
from tkinter import messagebox, simpledialog
import webbrowser

import paramiko


class Forward(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            channel = self.server.transport.open_channel(
                "direct-tcpip", ("127.0.0.1", 18742), self.client_address, timeout=10
            )
            with channel:
                while True:
                    ready, _, _ = select.select([self.request, channel], [], [], 30)
                    for src in ready:
                        data = src.recv(65536)
                        if not data:
                            return
                        target = channel if src is self.request else self.request
                        target.sendall(data)
        except (OSError, EOFError, paramiko.SSHException):
            return


class LocalViewer(socketserver.ThreadingTCPServer):
    daemon_threads = True


def show(root):
    pins = Path(__file__).resolve().parents[1] / ".remote-verification" / "known_hosts"
    with paramiko.SSHClient() as ssh:
        ssh.load_host_keys(str(pins))
        ssh.set_missing_host_key_policy(paramiko.RejectPolicy())
        hosts = list(ssh.get_host_keys().keys())
        if len(hosts) != 1 or hosts[0].startswith(("|", "[")):
            raise RuntimeError("expected one pinned project server")
        password = simpledialog.askstring(
            "agent小镇 · P8 回放", "原项目服务器 SSH 密码（仅在内存使用）", show="●", parent=root
        )
        if not password:
            return
        ssh.connect(hosts[0], username="ubuntu", password=password, allow_agent=False,
                    look_for_keys=False, timeout=15, auth_timeout=15)
        del password
        transport = ssh.get_transport()
        transport.set_keepalive(15)
        with LocalViewer(("127.0.0.1", 0), Forward) as http:
            http.transport = transport
            url = f"http://127.0.0.1:{http.server_address[1]}/acceptance.html"
            Thread(target=http.serve_forever, daemon=True).start()
            try:
                root.title("agent小镇 · P8 验收回放")
                tk.Label(root, text="只读回放已连接，关闭此窗口将断开连接。", padx=24, pady=12).pack()
                tk.Label(root, text="在顶部选择运行，切换到“零 LLM 回放”。").pack()
                tk.Button(root, text="打开回放工作台", command=lambda: webbrowser.open(url)).pack(pady=16)
                root.deiconify()
                webbrowser.open(url)
                root.mainloop()
            finally:
                http.shutdown()


if __name__ == "__main__":
    logging.getLogger("paramiko").disabled = True
    window = tk.Tk()
    window.withdraw()
    try:
        show(window)
    except Exception as error:
        messagebox.showerror("无法启动回放", f"{type(error).__name__}，请检查项目主机记录、连接和登录信息。")
