"""松果CAM 板子操作工具（在电脑上运行，要求已配置 SSH 免密：ssh-copy-id root@<板子IP>）。

    python tools/board.py deploy [embedeye]       # 部署一个或全部应用到 /maixapp/apps/ 并刷新首页
  python tools/board.py run --app embedeye --seconds 30   # 暂停首页启动器，在板子上运行并实时看日志，结束后自动恢复
  python tools/board.py run --autoshoot 4      # 回到预览 4 秒后自动拍一张（调试用）
  python tools/board.py set-key                # 把环境变量 MODELBEST_API_KEY 写进板子的 /root/pineacam/config.json
  python tools/board.py set-proxy URL          # 设置板端代理（留空则清除）
  python tools/board.py status                 # 板子状态一览
  python tools/board.py tunnel                 # 启动 USB 网桥（等同 tools/usbbridge.py）

Key 不经过对话：set-key 只读电脑上的环境变量，再经 SSH 写到板子，不落日志。
"""
import argparse
import io
import json
import os
import shlex
import subprocess
import sys
import tarfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
APPS_DIR = os.path.join(ROOT, "apps")
SHARED_DIR = os.path.join(ROOT, "shared", "pcamp")
APP_IDS = sorted(d for d in os.listdir(APPS_DIR) if os.path.isfile(os.path.join(APPS_DIR, d, "app.yaml")))
REMOTE_APP = lambda app_id: f"/maixapp/apps/{app_id}"   # noqa: E731
REMOTE_CFG = "/root/pineacam/config.json"

# 板子启动时串口/驱动会打一大堆底层日志，看应用日志时过滤掉
NOISE = ["Maix Comm", "COMM_", "SAMPLE-", "AX_VIN", "AX_POOL", "i2c_init", "maix multi-media",
         "maix npu", "ISP-", "vo "]


def ssh(board, command, data=None, timeout=120):
    return subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", f"root@{board}", command],
                          input=data, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)


def out(proc):
    return proc.stdout.decode("utf-8", errors="replace")


def remote_config(board):
    proc = ssh(board, f"cat {REMOTE_CFG} 2>/dev/null")
    text = out(proc).strip()
    return json.loads(text) if text.startswith("{") else {}


def _pack(app_id):
    """应用目录 + 共享模块 pcamp/ 打成一个 tar（排除 __pycache__）。"""
    base = os.path.join(APPS_DIR, app_id)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name in sorted(os.listdir(base)):
            if name == "__pycache__":
                continue
            tar.add(os.path.join(base, name), arcname=name,
                    filter=lambda ti: None if "__pycache__" in ti.name else ti)
        tar.add(SHARED_DIR, arcname="pcamp",
                filter=lambda ti: None if "__pycache__" in ti.name else ti)
    return buf.getvalue()


def cmd_deploy(args):
    app_ids = args.app or APP_IDS
    rc = 0
    for app_id in app_ids:
        cmd = (f"mkdir -p {REMOTE_APP(app_id)} && tar xzf - -C {REMOTE_APP(app_id)} && "
               f"python3 /maixapp/apps/gen_app_info.py >/dev/null 2>&1; grep -A3 '^\\[{app_id}\\]' /maixapp/apps/app.info")
        proc = ssh(args.board, cmd, data=_pack(app_id))
        text = out(proc).strip()
        print(text or f"{app_id}: deploy failed rc={proc.returncode}")
        rc = rc or proc.returncode
    return rc


def cmd_run(args):
    env = []
    if args.autoshoot:
        env.append(f"PINEACAM_AUTOSHOOT={args.autoshoot}")
    if args.speak is not None:
        env.append(f"PINEACAM_SPEAK={int(args.speak)}")
    if args.ee_auto:
        env.append("PINEACAM_EE_AUTO=" + shlex.quote(args.ee_auto))
    if args.ee_image:
        # Git Bash 会把以 / 开头的参数转成 Windows 路径，所以传不带开头的斜杠的路径，这里补上
        env.append("PINEACAM_EE_IMAGE=/" + shlex.quote(args.ee_image.lstrip("/")))
    if os.environ.get("PINEACAM_EE_TRACE"):
        env.append("PINEACAM_EE_TRACE=1")
    if os.environ.get("PINEACAM_EE_NOTES"):
        env.append("PINEACAM_EE_NOTES=1")
    script = (
        "systemctl stop launcher.service; sleep 1.5\n"
        "trap 'systemctl start launcher.service' EXIT\n"
        f"cd {REMOTE_APP(args.app)} && {' '.join(env)} timeout {args.seconds} python3 main.py 2>&1\n"
    )
    print(f"[board] 运行 {args.seconds}s（结束后自动恢复首页启动器）", flush=True)
    proc = subprocess.Popen(["ssh", "-o", "BatchMode=yes", f"root@{args.board}", "bash", "-s"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    proc.stdin.write(script.encode())
    proc.stdin.close()
    for line in iter(proc.stdout.readline, b""):
        text = line.decode("utf-8", errors="replace").rstrip()
        if text.strip() and not any(n in text for n in NOISE):
            print(text, flush=True)
    proc.wait()
    check = ssh(args.board, "systemctl is-active launcher.service", timeout=20)
    print(f"[board] launcher: {out(check).strip()}")


def cmd_set_key(args):
    key = (os.environ.get("MODELBEST_API_KEY") or "").strip()
    if not key:
        print("电脑的环境变量 MODELBEST_API_KEY 为空。先在终端里设置它，再运行本命令。")
        return 1
    cfg = remote_config(args.board)
    cfg["api_key"] = key
    return write_config(args.board, cfg, mask=True)


def cmd_set_proxy(args):
    cfg = remote_config(args.board)
    cfg["proxy"] = args.url or ""
    return write_config(args.board, cfg)


def write_config(board, cfg, mask=False):
    cfg.setdefault("api_key", "")
    cfg.setdefault("proxy", "")
    cfg.setdefault("speak", True)
    body = json.dumps(cfg, ensure_ascii=False, indent=1)
    proc = ssh(board, f"mkdir -p $(dirname {REMOTE_CFG}) && cat > {REMOTE_CFG} && chmod 600 {REMOTE_CFG}", data=body.encode())
    if proc.returncode:
        print(out(proc))
        return proc.returncode
    shown = dict(cfg)
    if mask and shown.get("api_key"):
        shown["api_key"] = shown["api_key"][:4] + "…" if len(shown["api_key"]) > 8 else "***"
    print(f"已写入板子 {REMOTE_CFG}: {json.dumps(shown, ensure_ascii=False)}")
    return 0


def cmd_status(args):
    script = r"""
echo "主机: $(hostname)   镜像: $(cat /boot/ver)"
echo "时间: $(date '+%F %T %Z')"
free -m | awk 'NR==2{printf "内存: 总 %sMB 可用 %sMB\n",$2,$7}'
ip -4 -o addr | awk '{print "网卡:",$2,$4}' | grep -v " lo "
python3 - <<'PY' 2>/dev/null
import socket
socket.setdefaulttimeout(4)
try:
    socket.getaddrinfo("api.modelbest.cn", 443); print("直连外网: 可以")
except Exception:
    print("直连外网: 不通（只有 USB 时请用 python tools/board.py tunnel）")
PY
echo "launcher: $(systemctl is-active launcher.service)"
python3 - <<'PY'
import json, os
p = "/root/pineacam/config.json"
if os.path.isfile(p):
    c = json.load(open(p))
    k = c.get("api_key", "")
    print("配置: Key", "已配置" if k else "未配置", "| 代理", c.get("proxy") or "无")
else:
    print("配置: 还没有 /root/pineacam/config.json")
PY
grep -c "^\[" /maixapp/apps/app.info | xargs echo "已安装应用数:"
grep -q "^\[pineacam_eye\]" /maixapp/apps/app.info && echo "pineacam_eye: 已安装" || echo "pineacam_eye: 未安装"
grep -q "^\[embedeye\]" /maixapp/apps/app.info && echo "embedeye: 已安装" || echo "embedeye: 未安装"
test -f /maixapp/modelbest/run/busy && echo "busy: 占用中" || echo "busy: 空闲"
"""
    proc = ssh(args.board, "bash -s", data=script.encode(), timeout=60)
    print("\n".join(l for l in out(proc).splitlines() if l.strip() and not any(n in l for n in NOISE)))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--board", default=os.environ.get("PINEACAM_BOARD", "10.113.34.1"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("deploy")
    # choices 把 app_id 限死在已有的目录名里：它要拼进 SSH 命令和本地路径，不设限就等于留了个注入入口
    p.add_argument("app", nargs="*", choices=APP_IDS, help="只部署指定应用，默认全部")
    p.set_defaults(fn=cmd_deploy)
    p = sub.add_parser("run")
    p.add_argument("--app", default=APP_IDS[0], choices=APP_IDS)
    p.add_argument("--seconds", type=int, default=30)
    p.add_argument("--autoshoot", type=float, default=0)
    p.add_argument("--speak", type=int, default=None)
    p.add_argument("--ee-auto", default="", help="EmbedEye：回到预览后自动提问，多个问题用 | 分隔")
    p.add_argument("--ee-image", default="", help="EmbedEye：用固定图片代替拍照（板子上的路径，不要以 / 开头，如 root/x.jpg）")
    p.set_defaults(fn=cmd_run)
    sub.add_parser("set-key").set_defaults(fn=cmd_set_key)
    p = sub.add_parser("set-proxy")
    p.add_argument("url", nargs="?", default="")
    p.set_defaults(fn=cmd_set_proxy)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    p = sub.add_parser("tunnel")
    p.set_defaults(fn=lambda a: subprocess.call([sys.executable, os.path.join(HERE, "usbbridge.py"), "--board", a.board]))
    args = ap.parse_args()
    sys.exit(args.fn(args) or 0)


if __name__ == "__main__":
    main()
