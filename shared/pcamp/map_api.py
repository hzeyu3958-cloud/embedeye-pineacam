"""MAP 平台（api.modelbest.cn）客户端：OpenAI 兼容的看图问答 + VoxCPM 流式语音合成。

个人 API Key 走 `Authorization: Bearer`，不需要设备签名。请求经 requests 发出，
可用 config["proxy"] 指向电脑的 USB 隧道（板子没连 Wi-Fi 也能用）。
"""
import base64
import binascii
import json
import logging
import socket
from urllib.parse import urlsplit

import requests


def _proxy_alive(proxy, timeout=0.6):
    """代理端口有监听才算可用。板子直连网络时，配置里残留的隧道地址不应让请求失败。"""
    parts = urlsplit(proxy if "://" in proxy else "http://" + proxy)
    host, port = parts.hostname, parts.port or 8080
    if not host:
        return False
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


class MapError(Exception):
    def __init__(self, message, status=None, body=""):
        super().__init__(message)
        self.status = status
        self.body = body


class MapClient:
    def __init__(self, cfg):
        self.base = cfg["base_url"].rstrip("/")
        self.key = cfg.get("api_key", "")
        proxy = cfg.get("proxy") or None
        if proxy and not _proxy_alive(proxy):
            # 配置里的代理通常是从电脑借网络用的 USB 隧道；板子自己能上网时它就不该再被使用
            logging.getLogger("pcamp.map").warning("代理 %s 不可用，改为直连", proxy)
            proxy = None
        self.proxies = {"http": proxy, "https": proxy} if proxy else None
        self.timeout = (10, 90)          # 连接 / 读

    # ------------------------------------------------------------------ 基础
    def _headers(self):
        return {"Authorization": "Bearer " + self.key, "Content-Type": "application/json"}

    @staticmethod
    def _explain(resp):
        body = resp.text[:200].replace("\n", " ")
        if resp.status_code == 401:
            return MapError("API Key 无效或没有权限（401）", 401, body)
        if resp.status_code == 404:
            return MapError("模型不存在（404）", 404, body)
        if resp.status_code == 429:
            return MapError("请求太频繁或额度用尽（429）", 429, body)
        return MapError(f"MAP 返回 {resp.status_code}", resp.status_code, body)

    def _wrap(self, fn):
        try:
            return fn()
        except requests.exceptions.ProxyError as exc:
            raise MapError("代理不可达：USB 隧道没启动？") from exc
        except requests.exceptions.ConnectTimeout as exc:
            raise MapError("连接超时：板子没有网络") from exc
        except requests.exceptions.ConnectionError as exc:
            raise MapError("网络连接失败：板子没有网络") from exc
        except requests.exceptions.Timeout as exc:
            raise MapError("请求超时") from exc

    # ------------------------------------------------------------------ 模型
    def complete(self, model, messages, max_tokens=600, images=None):
        """通用对话补全，返回文字。images 是 JPEG 字节列表（放在最后一条 user 消息里）。"""
        messages = [dict(m) for m in messages]
        if images:
            last = messages[-1]
            parts = [{"type": "text", "text": last["content"]}]
            for jpeg in images:
                parts.append({"type": "image_url", "image_url": {
                    "url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")}})
            last["content"] = parts
        payload = {"model": model, "messages": messages, "stream": False, "max_tokens": max_tokens}

        def go():
            r = requests.post(self.base + "/v1/chat/completions", headers=self._headers(),
                              data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                              proxies=self.proxies, timeout=self.timeout)
            if r.status_code != 200:
                raise self._explain(r)
            data = r.json()
            try:
                text = data["choices"][0]["message"]["content"]
            except (KeyError, IndexError, TypeError):
                raise MapError("返回里没有文字结果", 200, r.text[:200])
            return (text or "").strip()
        return self._wrap(go)

    def list_models(self):
        def go():
            r = requests.get(self.base + "/v1/models", headers=self._headers(),
                             proxies=self.proxies, timeout=self.timeout)
            if r.status_code != 200:
                raise self._explain(r)
            return [m.get("id") for m in r.json().get("data", [])]
        return self._wrap(go)

    def describe(self, jpeg, prompt, model=None, max_tokens=300):
        """拍一张照片问 MiniCPM-V，返回文字回答。"""
        model = model or "MiniCPM-V-4.7-35B-A3B"
        if not (jpeg[:2] == b"\xff\xd8" and jpeg[-2:] == b"\xff\xd9"):
            raise MapError("不是合法的 JPEG 数据")
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {
                    "url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")}},
            ]}],
            "stream": False,
            "max_tokens": max_tokens,
        }

        def go():
            r = requests.post(self.base + "/v1/chat/completions", headers=self._headers(),
                              data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                              proxies=self.proxies, timeout=self.timeout)
            if r.status_code != 200:
                raise self._explain(r)
            data = r.json()
            try:
                text = data["choices"][0]["message"]["content"]
            except (KeyError, IndexError, TypeError):
                raise MapError("返回里没有文字结果", 200, r.text[:200])
            if not isinstance(text, str) or not text.strip():
                raise MapError("模型没有返回内容")
            return text.strip()
        return self._wrap(go)

    # ------------------------------------------------------------------ 语音
    def tts_wav_stream(self, text, model=None, voice="default", speed=None):
        """VoxCPM 语音合成。按到达顺序 yield WAV 分片（拼起来是一整个 WAV）。

        SSE 每条：data: {"type": "speech.audio.delta", "audio": "<base64>"}
        结束：data: {"type": "speech.audio.done"}
        """

        def go():
            payload = {"model": model or "VoxCPM2", "input": text, "response_format": "wav"}
            if voice:
                payload["voice"] = voice
            if speed:
                payload["speed"] = speed
            return requests.post(self.base + "/v1/audio/speech", headers=self._headers(),
                                 data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                 proxies=self.proxies, timeout=self.timeout, stream=True)
        resp = self._wrap(go)
        try:
            if resp.status_code != 200:
                raise self._explain(resp)
            for raw in resp.iter_lines(decode_unicode=True):
                if not raw or not raw.startswith("data:"):
                    continue
                body = raw[5:].strip()
                if body == "[DONE]":
                    break
                try:
                    event = json.loads(body)
                except ValueError:
                    continue
                kind = event.get("type")
                if kind == "speech.audio.delta":
                    encoded = event.get("audio") or event.get("delta")
                    if not isinstance(encoded, str):
                        continue
                    try:
                        yield base64.b64decode(encoded, validate=True)
                    except (binascii.Error, ValueError):
                        continue
                elif kind == "speech.audio.done":
                    break
                elif kind == "error":
                    raise MapError("语音合成失败：" + json.dumps(event, ensure_ascii=False)[:160])
        finally:
            resp.close()
