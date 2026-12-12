"""电脑侧 USB 网桥：让只连了 USB 的板子借用电脑的网络（不需要管理员权限，不用连 Wi-Fi）。

原理
  1. 电脑上起一个只监听 127.0.0.1 的 HTTP CONNECT 代理（只放行 443 端口）；
  2. `ssh -R` 把板子的 127.0.0.1:<port> 反向映射到电脑的这个代理；
  3. 板子上的程序设置 proxy = http://127.0.0.1:<port> 即可访问 HTTPS。

TLS 是端到端的（代理只转发密文），API Key 不会经过电脑明文。代理不记录任何内容，只打印连过的主机名。

用法
  python tools/usbbridge.py --board 10.113.34.1            # 前台运行，Ctrl-C 停止
  python tools/usbbridge.py --board 10.113.34.1 --check    # 只做一次连通性自检
"""
import argparse
import select
import socket
import subprocess
import sys
import threading
import time

BIND = "127.0.0.1"
ALLOW_PORTS = {443}


class Proxy(threading.Thread):
    daemon = True

    def __init__(self, port):
        super().__init__(name="usbbridge-proxy")
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((BIND, port))
        self.sock.listen(16)
        self.port = port

    def run(self):
        while True:
            try:
                client, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self.serve, args=(client,), daemon=True).start()

    def serve(self, client):
        client.settimeout(20)
        try:
            buf = b""
            while b"\r\n\r\n" not in buf and len(buf) < 8192:
                part = client.recv(4096)
                if not part:
                    return
                buf += part
            first = buf.split(b"\r\n", 1)[0].decode("latin-1")
            parts = first.split()
            if len(parts) < 2 or parts[0].upper() != "CONNECT":
                client.sendall(b"HTTP/1.1 405 Method Not Allowed\r\nConnection: close\r\n\r\n")
                return
            host, _, port = parts[1].rpartition(":")
            if int(port or 0) not in ALLOW_PORTS:
                client.sendall(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
                return
            upstream = socket.create_connection((host, int(port)), timeout=15)
            upstream.settimeout(None)
            client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            print(f"[bridge] CONNECT {host}:{port}", flush=True)
            client.settimeout(None)
            peers = (client, upstream)
            open_ = {client, upstream}
            while len(open_) == 2:
                readable, _, _ = select.select(list(open_), [], [], 60)
                for s in readable:
                    try:
                        data = s.recv(65536)
                    except OSError:
                        data = b""
                    if data:
                        (upstream if s is client else client).sendall(data)
                    else:
                        open_.discard(s)
        except Exception as exc:
            try:
                client.sendall(f"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n".encode())
            except OSError:
                pass
            print(f"[bridge] error: {type(exc).__name__}: {exc}", flush=True)
        finally:
            for s in (client, locals().get("upstream")):
                try:
                    s.close()
                except Exception:
                    pass


def tunnel(board, port, stop, holder):
    """维持 ssh -R 隧道，断了自动重连。holder[0] 是当前 ssh 进程，stop 时结束它。"""
    cmd = ["ssh", "-N",
           "-o", "BatchMode=yes", "-o", "ExitOnForwardFailure=yes",
           "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3",
           "-o", "StrictHostKeyChecking=accept-new",
           "-R", f"127.0.0.1:{port}:127.0.0.1:{port}", f"root@{board}"]
    while not stop.is_set():
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        holder[0] = proc
        print(f"[bridge] 隧道已启动 -> root@{board} 127.0.0.1:{port}", flush=True)
        _, err = proc.communicate()
        holder[0] = None
        if stop.is_set():
            break
        print(f"[bridge] 隧道断开（{err.decode(errors='replace').strip()[:160]}），2 秒后重连", flush=True)
        stop.wait(2)


def check(board, port):
    """在板子上经隧道访问一次 MAP，返回 (退出码, 输出)。"""
    script = (
        "import requests\n"
        f"r = requests.get('https://api.modelbest.cn/v1/models', proxies={{'https': 'http://127.0.0.1:{port}'}}, timeout=20)\n"
        "print('HTTP', r.status_code)\n"
    )
    proc = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", f"root@{board}", "python3", "-"],
                          input=script.encode(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=40)
    return proc.returncode, proc.stdout.decode(errors="replace").strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--board", required=True, help="板子地址，如 10.113.34.1")
    ap.add_argument("--port", type=int, default=18080)
    ap.add_argument("--check", action="store_true", help="自检后退出")
    args = ap.parse_args()

    proxy = Proxy(args.port)
    proxy.start()
    stop = threading.Event()
    holder = [None]
    threading.Thread(target=tunnel, args=(args.board, args.port, stop, holder), daemon=True).start()
    time.sleep(2.5)
    rc, out = check(args.board, args.port)
    print(f"[bridge] 板子侧自检: rc={rc} {out.splitlines()[-1] if out else ''}", flush=True)
    ok = "HTTP 200" in out or "HTTP 401" in out
    if args.check:
        stop.set()
        return 0 if ok else 1
    print("[bridge] 运行中。板子上设置 proxy = http://127.0.0.1:%d  Ctrl-C 停止" % args.port, flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        stop.set()
        if holder[0] is not None:
            holder[0].terminate()
    return 0


if __name__ == "__main__":
    sys.exit(main())
