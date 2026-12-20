"""通过 GitHub REST API 推送本地提交（git push 走不通时的备用通道）。

适用场景：代理只放行 api.github.com、不放行 github.com（git 的 HTTP 通道）。
做法：按 git 的数据模型，用 API 依次创建 blob -> tree -> commit，再把远端分支指向新提交。
内容直接取自本地提交（git cat-file），与 git push 的结果一致。

用法：python tools/gh_api_push.py [--branch main] [--remote origin] [--force]

注意：这里推的是「本地整棵树」。远端如果有本地没有的改动（典型是在 GitHub 网页上直接改了文件），
默认会停下而不是覆盖——整树压上去会把那些改动悄悄抹掉。先 fetch、把远端改动合进本地再推；
确认要覆盖才加 --force。
"""
import argparse
import base64
import json
import os
import subprocess
import time
import sys


def git(*args, binary=False):
    return subprocess.run(["git", *args], stdout=subprocess.PIPE, check=True).stdout if binary \
        else subprocess.run(["git", *args], stdout=subprocess.PIPE, check=True).stdout.decode().strip()


def gh(method, path, body=None, tries=5):
    """调 GitHub API。代理偶发断连（unexpected EOF / 502），失败自动重试；写操作失败后重试是安全的（内容按哈希去重）。"""
    last = ""
    for attempt in range(tries):
        cmd = ["gh", "api", "-X", method, path]
        if body is not None:
            cmd += ["--input", "-"]
        proc = subprocess.run(cmd, input=json.dumps(body).encode() if body is not None else None,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if proc.returncode == 0:
            return json.loads(proc.stdout) if proc.stdout.strip() else {}
        last = proc.stderr.decode(errors="replace")[:200]
        print(f"  重试 {attempt + 1}/{tries - 1}：{method} {path.split('/')[-1] or path} - {last.splitlines()[-1][:90]}", flush=True)
        time.sleep(2 + attempt * 2)
    raise RuntimeError(f"{method} {path} 失败: {last}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--branch", default="main")
    ap.add_argument("--remote", default="origin")
    ap.add_argument("--force", action="store_true",
                    help="远端有本地没有的改动时照样覆盖（默认停下：别抹掉网页上做的编辑）")
    args = ap.parse_args()

    url = git("remote", "get-url", args.remote)
    repo = url.split("github.com/")[-1].removesuffix(".git")
    local_tree = git("rev-parse", "HEAD^{tree}")
    remote_ref = f"heads/{args.branch}"
    try:
        remote_commit = gh("GET", f"repos/{repo}/git/ref/{remote_ref}")["object"]["sha"]
        remote_tree = gh("GET", f"repos/{repo}/git/commits/{remote_commit}")["tree"]["sha"]
        if remote_tree == local_tree:
            print(f"远端 {args.branch} 已是最新（树 {local_tree[:7]}），无需上传")
            return 0
        parents = [remote_commit]
    except RuntimeError:
        parents = []                                   # 远端分支还不存在（空仓库）
    if parents and not args.force and \
            remote_tree not in git("log", "--format=%T", "HEAD").splitlines():
        # 远端这棵树不在本地任何一次提交里：说明远端有本地没见过的内容，整树推上去就会把它抹掉
        raise SystemExit(
            f"远端 {args.branch}（提交 {remote_commit[:7]}）有本地历史里没有的改动，多半是有人在网页上改过。\n"
            f"先 git fetch {args.remote} 看看差在哪，把改动合进本地再推；确认要覆盖就加 --force。")

    entries, uploaded = [], 0
    for line in git("ls-tree", "-r", "-z", "HEAD").split("\0"):
        if not line:
            continue
        meta, path = line.split("\t", 1)
        mode, obj_type, sha = meta.split()
        data = git("cat-file", "blob", sha, binary=True)
        blob = gh("POST", f"repos/{repo}/git/blobs",
                  {"content": base64.b64encode(data).decode(), "encoding": "base64"})
        entries.append({"path": path, "mode": mode, "type": "blob", "sha": blob["sha"]})
        uploaded += 1
        print(f"  上传 {uploaded:2d}  {path}  ({len(data)} 字节)", flush=True)

    tree = gh("POST", f"repos/{repo}/git/trees", {"tree": entries})
    if tree["sha"] != local_tree:
        raise SystemExit(f"目录树不一致：本地 {local_tree} 远端 {tree['sha']}")
    commit = gh("POST", f"repos/{repo}/git/commits",
                {"message": git("log", "-1", "--format=%B"), "tree": tree["sha"], "parents": parents})
    if parents:
        gh("PATCH", f"repos/{repo}/git/refs/{remote_ref}", {"sha": commit["sha"], "force": False})
    else:
        gh("POST", f"repos/{repo}/git/refs", {"ref": f"refs/{remote_ref}", "sha": commit["sha"]})
    print(f"完成：{uploaded} 个文件，树 {tree['sha'][:7]} 与本地一致，远端提交 {commit['sha'][:7]} -> {args.branch}")
    print(f"https://github.com/{repo}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
