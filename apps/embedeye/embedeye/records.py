"""提问记录：每次提问存到 data/records/<时间戳>/，供回放和人工复核。

目录内容（与任务书一致）：
    meta.json      问题、意图、模型名、波特率、耗时、提交号、记录格式版本
    photo.jpg      发给模型的原图
    serial.txt     串口快照（没有则为空文件）
    messages.json  实际发送的提示词和知识库条目（不含图片 base64 和请求头）
    response.txt   模型原始回复
    answer.json    解析结果

探针记录（可以没有照片和模型回复）：
    probe/raw-0001.bin    每块原始采样字节，按块号，绝不反序、不拼接
    probe/meta.json       校准快照、位序、每块文件名/SHA-256/长度/单调时钟、传输错误
    probe/measurement.json 解码结果（算法版本、状态、原因、用到的块、数值）
根 meta.json 里的 probe 键只是索引，回放以 probe/meta.json 为准。

写入失败只打日志，绝不影响回答本身。
"""
import hashlib
import json
import logging
import os
import time

log = logging.getLogger("embedeye.records")

FORMAT_VERSION = 1
PROBE_FORMAT = 1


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


# ---------------------------------------------------------------- 探针记录
def sha256(raw):
    return hashlib.sha256(bytes(raw or b"")).hexdigest()


def probe_index(measurement, request_id):
    """根 meta.json 里的探针索引：够回放找到 probe/，不重复存数值细节。"""
    measurement = measurement or {}
    return {"format": PROBE_FORMAT, "dir": "probe", "request": request_id,
            "algorithm": measurement.get("algorithm", ""),
            "source": measurement.get("source", ""),
            "status": measurement.get("status", ""),
            "reason": measurement.get("reason", ""),
            "values": dict(measurement.get("values") or {})}


def _read_json(path, default):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def save_probe(directory, capture, measurement, calibration=None, summary=None,
               question="", request_id=""):
    """把探针结果写进 <记录>/probe/，并把索引合并进根 meta.json。

    返回 {"ok": bool, "dir": probe 目录, "request": 请求编号}；写失败不抛异常。
    """
    capture = capture or {}
    measurement = measurement or {}
    calibration = calibration or (capture.get("calibration") or {})
    request_id = request_id or time.strftime("%Y%m%d_%H%M%S")
    probe_dir = os.path.join(directory, "probe")
    try:
        os.makedirs(probe_dir, exist_ok=True)
        blocks = []
        for position, block in enumerate(capture.get("blocks") or [], 1):
            index = int(block.get("index") or position)
            name = "raw-%04d.bin" % index
            raw = bytes(block.get("raw") or b"")
            with open(os.path.join(probe_dir, name), "wb") as handle:
                handle.write(raw)                      # 原样保存：不反序、不拼接、不补零
            blocks.append({"index": index, "file": name, "sha256": sha256(raw),
                           "expected_len": block.get("expected_len"),
                           "got_len": block.get("got_len", len(raw)),
                           "started_ns": block.get("started_ns"),
                           "ended_ns": block.get("ended_ns"),
                           "error": block.get("error") or ""})
        meta = {
            "format": PROBE_FORMAT,
            "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "request": request_id,
            "source": calibration.get("source") or measurement.get("source") or "",
            "algorithm": measurement.get("algorithm", ""),
            "kind": measurement.get("kind", "uart"),
            "bit_order": {"spi": calibration.get("spi_bit_order", "msb"),
                          "uart": calibration.get("uart_data_order", "lsb")},
            "block_bytes": capture.get("block_bytes"),
            "capture": {"status": capture.get("status", ""),
                        "reason": capture.get("reason", ""),
                        "elapsed_s": capture.get("elapsed_s", 0.0),
                        "transfers": capture.get("transfers", 0)},
            "calibration": calibration,
            "blocks": blocks,
            "commit": code_commit(),
        }
        _write_json(os.path.join(probe_dir, "meta.json"), meta)
        saved = dict(measurement)
        if summary is not None:
            saved["summary"] = summary
        _write_json(os.path.join(probe_dir, "measurement.json"), saved)
        _merge_meta(directory, probe_index(measurement, request_id), question)
        return {"ok": True, "dir": probe_dir, "request": request_id}
    except (OSError, TypeError, ValueError) as exc:
        log.warning("探针记录写入失败(%s): %s", directory, exc)
        return {"ok": False, "dir": probe_dir, "request": request_id, "error": str(exc)[:120]}


def _merge_meta(directory, index, question=""):
    """把探针索引并进根 meta.json。探针记录可以没有照片/模型回复，所以这里能自己建 meta。"""
    path = os.path.join(directory, "meta.json")
    meta = _read_json(path, None)
    if not isinstance(meta, dict):
        meta = {"format": FORMAT_VERSION, "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "intent": "probe", "commit": code_commit()}
    if question:
        meta["question"] = question
    meta["probe"] = index
    _write_json(path, meta)
    return meta


def load_probe(directory):
    """读回探针记录；没有 probe/ 或 meta 坏掉时返回 None（旧记录就是这样）。"""
    probe_dir = os.path.join(directory, "probe")
    meta = _read_json(os.path.join(probe_dir, "meta.json"), None)
    if not isinstance(meta, dict):
        return None
    measurement = _read_json(os.path.join(probe_dir, "measurement.json"), {})
    blocks = []
    for entry in meta.get("blocks") or []:
        name = entry.get("file") or ""
        raw, error = b"", ""
        if name:
            try:
                with open(os.path.join(probe_dir, name), "rb") as handle:
                    raw = handle.read()
            except OSError as exc:
                error = "missing_block: %s" % exc
        blocks.append({"index": entry.get("index"), "raw": raw, "file": name,
                       "sha256": entry.get("sha256"), "expected_len": entry.get("expected_len"),
                       "got_len": entry.get("got_len", len(raw)),
                       "started_ns": entry.get("started_ns"), "ended_ns": entry.get("ended_ns"),
                       "error": entry.get("error") or error})
    return {"dir": probe_dir, "meta": meta, "measurement": measurement,
            "summary": (measurement or {}).get("summary"), "blocks": blocks,
            "calibration": meta.get("calibration") or {},
            "source": meta.get("source", ""), "request": meta.get("request", "")}
