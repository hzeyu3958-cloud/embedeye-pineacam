"""提问记录：每次提问存到 data/records/<时间戳>/，供回放和人工复核。

目录内容（与任务书一致）：
    meta.json      问题、意图、模型名、波特率、耗时、提交号、记录格式版本
    photo.jpg      发给模型的原图
    serial.txt     串口快照（没有则为空文件）
    messages.json  实际发送的提示词和知识库条目（不含图片 base64 和请求头）
    response.txt   模型原始回复
    answer.json    解析结果

写入失败只打日志，绝不影响回答本身。
"""
import json
import logging
import os
import time

log = logging.getLogger("embedeye.records")

FORMAT_VERSION = 1


def code_commit():
    """记录代码提交号：优先环境变量（部署时写入），其次应用目录下的 COMMIT 文件。"""
    for key in ("PINEACAM_EE_COMMIT", "GIT_COMMIT"):
        value = os.environ.get(key, "").strip()
        if value:
            return value
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        with open(os.path.join(here, "COMMIT"), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def new_dir(data_dir, tag="", when=None):
    """建一个不重名的新记录目录，返回路径。"""
    stamp = time.strftime("%Y%m%d_%H%M%S", time.localtime(when or time.time()))
    name = f"{stamp}_{tag}" if tag else stamp
    path = os.path.join(data_dir, "records", name)
    os.makedirs(path, exist_ok=True)
    suffix = 1
    while os.listdir(path):                        # 同一秒内多条：加序号，不覆盖
        suffix += 1
        path = os.path.join(data_dir, "records", f"{name}_{suffix}")
        os.makedirs(path, exist_ok=True)
    return path


def answer_dict(answer):
    return {"conclusion": answer.conclusion, "causes": list(answer.causes),
            "steps": list(answer.steps), "oral": answer.oral}


def _write_json(path, data):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _write_text(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text or "")


def save(directory, question, result, jpeg=None, serial_text="", use_kb=True,
         baud=None, baud_switched=False, serial_ok=True, extra=None):
    """写一份完整记录，返回是否写成功。"""
    try:
        os.makedirs(directory, exist_ok=True)
        if jpeg:
            with open(os.path.join(directory, "photo.jpg"), "wb") as f:
                f.write(jpeg)
        _write_text(os.path.join(directory, "serial.txt"), serial_text)
        _write_text(os.path.join(directory, "response.txt"), result.raw_response)
        _write_json(os.path.join(directory, "messages.json"),
                    {"messages": result.messages, "kb_snippets": list(result.kb_snippets)})
        _write_json(os.path.join(directory, "answer.json"), answer_dict(result.answer))
        meta = {
            "format": FORMAT_VERSION,
            "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "question": question,
            "intent": result.intent,
            "intent_label": result.intent_label,
            "model": result.model,
            "used_image": result.used_image,
            "use_kb": bool(use_kb),
            "kb_titles": [s.split("\n")[0] for s in result.kb_snippets],
            "serial_chars": result.serial_chars,
            "serial_ok": bool(serial_ok),
            "serial_baud": baud,
            "serial_baud_switched": bool(baud_switched),
            "elapsed_s": round(result.elapsed_s, 3),
            "commit": code_commit(),
        }
        if extra:
            meta.update(extra)
        _write_json(os.path.join(directory, "meta.json"), meta)
        return True
    except (OSError, TypeError, ValueError) as exc:
        log.warning("记录写入失败(%s): %s", directory, exc)
        return False


def load(directory):
    """读回一条记录；缺的文件给空值，方便回放旧记录。"""
    def text(name, default=""):
        try:
            with open(os.path.join(directory, name), encoding="utf-8", newline="") as f:
                return f.read()
        except OSError:
            return default

    def json_file(name, default):
        try:
            with open(os.path.join(directory, name), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return default

    photo = b""
    try:
        with open(os.path.join(directory, "photo.jpg"), "rb") as f:
            photo = f.read()
    except OSError:
        pass
    meta = json_file("meta.json", {})
    return {
        "dir": directory,
        "meta": meta,
        "question": meta.get("question", ""),
        "answer": json_file("answer.json", {}),
        "messages": json_file("messages.json", {}),
        "response": text("response.txt"),
        "serial": text("serial.txt"),
        "photo": photo,
    }
