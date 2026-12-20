"""tools/gh_api_push.py：推的是本地整棵树，推之前要分清三种情况。

远端已是最新 / 远端就是本地某次提交（正常往前推）/ 远端有本地没见过的内容（网页上改过）。
第三种默认停下：整树压上去会把网页上的编辑悄悄抹掉（README 头图就这么丢过一次）。
不联网：git 和 gh 都换成假的。
"""
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LOCAL_TREE = "L" * 40          # 本地 HEAD 的树
OLD_TREE = "O" * 40            # 本地上一次推送时的树
WEB_TREE = "W" * 40            # 网页上改出来的树，本地历史里没有


@pytest.fixture
def tool(monkeypatch):
    spec = importlib.util.spec_from_file_location("ee_gh_api_push", ROOT / "tools" / "gh_api_push.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    state = {"remote_tree": OLD_TREE, "remote_fail": False, "writes": []}

    def git(*args, binary=False):
        if binary:
            return b"hello"
        return {
            ("remote", "get-url", "origin"): "https://github.com/me/repo.git",
            ("rev-parse", "HEAD^{tree}"): LOCAL_TREE,
            ("ls-tree", "-r", "-z", "HEAD"): "100644 blob %s\tREADME.md" % ("a" * 40),
            ("log", "-1", "--format=%B"): "fix: something",
            ("log", "--format=%T", "HEAD"): "%s\n%s" % (LOCAL_TREE, OLD_TREE),
        }[args]

    def gh(method, path, body=None, tries=5):
        if path.endswith("/git/ref/heads/main"):
            if state["remote_fail"]:
                raise RuntimeError("404")
            return {"object": {"sha": "c0ffee"}}
        if method == "GET":
            return {"tree": {"sha": state["remote_tree"]}}
        state["writes"].append((method, path))         # 写操作都记下来
        return {"sha": LOCAL_TREE}

    monkeypatch.setattr(module, "git", git)
    monkeypatch.setattr(module, "gh", gh)
    module.state = state
    return module


def run(tool, monkeypatch, *extra):
    monkeypatch.setattr(sys, "argv", ["gh_api_push.py", *extra])
    return tool.main()


def test_remote_already_up_to_date_uploads_nothing(tool, monkeypatch, capsys):
    tool.state["remote_tree"] = LOCAL_TREE
    assert run(tool, monkeypatch) == 0
    assert tool.state["writes"] == []
    assert "已是最新" in capsys.readouterr().out


def test_remote_matching_local_history_is_pushed(tool, monkeypatch):
    assert run(tool, monkeypatch) == 0                 # 远端的树 = 本地 HEAD~1 的树
    methods = [method for method, _path in tool.state["writes"]]
    assert methods.count("POST") == 3                  # blob、tree、commit
    assert ("PATCH", "repos/me/repo/git/refs/heads/main") in tool.state["writes"]


def test_remote_with_unseen_changes_is_not_overwritten(tool, monkeypatch):
    tool.state["remote_tree"] = WEB_TREE
    with pytest.raises(SystemExit) as info:
        run(tool, monkeypatch)
    assert "--force" in str(info.value) and "git fetch" in str(info.value)
    assert tool.state["writes"] == []                  # 一个字节都没传


def test_force_overwrites_unseen_changes(tool, monkeypatch):
    tool.state["remote_tree"] = WEB_TREE
    assert run(tool, monkeypatch, "--force") == 0
    assert ("POST", "repos/me/repo/git/commits") in tool.state["writes"]


def test_missing_remote_branch_is_created(tool, monkeypatch):
    tool.state["remote_fail"] = True
    assert run(tool, monkeypatch) == 0
    assert ("POST", "repos/me/repo/git/refs") in tool.state["writes"]
