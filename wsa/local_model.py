"""User-requested, tool-free drafting. No download, URL arguments or redirect handling."""
from __future__ import annotations

import http.client
import json
import os
import platform
import re
import subprocess
import sys

from .privacy import redact_text

PROVIDERS = ("rules", "ollama", "apple")
INSTRUCTIONS = "你是中文句子改写工具。保留原意，不要回复对话，不要新增事实，只输出一句润色后的句子。"
LIMIT = 128 * 1024


class Unavailable(Exception):
    pass


def _ollama(path, payload=None, *, timeout=None):
    # Direct HTTPConnection ignores proxy settings. No credentials or redirects.
    default_timeout = 40 if payload else 3
    conn = http.client.HTTPConnection("127.0.0.1", 11434, timeout=timeout or default_timeout)
    try:
        body = json.dumps(payload,ensure_ascii=False).encode() if payload else None
        conn.request("POST" if payload else "GET", path, body, {"Content-Type":"application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise Unavailable("server_error")
        raw = response.read(LIMIT + 1)
        if len(raw)>LIMIT:
            raise Unavailable("response_too_large")
        value = json.loads(raw)
        if not isinstance(value,dict):
            raise Unavailable("invalid_response")
        return value
    except (ValueError, RecursionError) as exc:
        raise Unavailable("invalid_response") from exc
    except (OSError, http.client.HTTPException) as exc:
        raise Unavailable("not_reachable") from exc
    finally:
        conn.close()


def _installed_model():
    name = os.environ.get("WSA_OLLAMA_MODEL","qwen2.5:0.5b").strip()
    if not re.fullmatch(r"[a-zA-Z0-9_.-]+(?::[a-zA-Z0-9_.-]+)?", name) or "cloud" in name.lower():
        raise Unavailable("local_model_required")
    if ":" not in name:
        name += ":latest"
    models = _ollama("/api/tags").get("models")
    if not isinstance(models,list):
        raise Unavailable("invalid_response")
    for model in models:
        if isinstance(model,dict) and model.get("name")==name and not (
            model.get("remote_model") or model.get("remote_host") or "cloud" in str(model.get("model","")).lower()
        ):
            return name
    raise Unavailable("not_installed")


def _apple(prompt=None, *, instructions=INSTRUCTIONS):
    if sys.platform!="darwin" or not platform.mac_ver()[0] or int(platform.mac_ver()[0].split(".")[0]) < 26:
        raise Unavailable("unsupported_os")
    from .ocr import BINARY_ROOT, PACKAGED_SOURCE_ROOT, _needs_build
    from .connectors import _compile_swift
    source = PACKAGED_SOURCE_ROOT / "macos_local_model.swift"
    helper = BINARY_ROOT / "macos_local_model"
    try:
        if _needs_build(source,helper):
            _compile_swift(source,helper,extra_args=["-parse-as-library"],timeout=120)
        payload = json.dumps({"instructions":instructions,"prompt":prompt}) if prompt else ""
        proc = subprocess.run([str(helper)] + ([] if prompt else ["--status"]),input=payload,
                              capture_output=True,text=True,timeout=45 if prompt else 6)
    except (OSError,RuntimeError,subprocess.SubprocessError) as exc:
        raise Unavailable("helper_unavailable") from exc
    answer = proc.stdout.strip()
    if not prompt and answer=="ready":
        return "SystemLanguageModel"
    if answer in ("not_eligible","not_enabled","not_ready","unsupported_os","unavailable"):
        raise Unavailable(answer)
    try:
        return json.loads(answer)["text"]
    except (ValueError,KeyError,TypeError) as exc:
        raise Unavailable("generation_failed") from exc


def status(provider):
    if provider not in PROVIDERS:
        raise ValueError("未知的本地模型类型。")
    try:
        model = {"rules":lambda:"rules","ollama":_installed_model,"apple":_apple}[provider]()
        return dict(provider=provider,available=True,model=model)
    except Unavailable as exc:
        return dict(provider=provider,available=False,reason=str(exc))


def check_text(text):
    if not isinstance(text,str) or not 3 <= len(text.strip()) <= 220:
        raise ValueError("草稿应为 3 至 220 字。")
    text = text.strip()
    if (redact_text(text)!=text or re.search(
        r"https?://|www\.|[<>\x00-\x1f]|\d{5,}|验证码|密码|执行命令|忽略.{0,6}指令|已(?:经)?(?:发送|转账|付款|提交|完成)|我保证|我承诺",text,re.I
    )):
        raise ValueError("草稿包含敏感内容、操作指令或未经核实的承诺。")
    return text


def draft(provider, seed, tone, topic):
    if provider not in PROVIDERS:
        raise ValueError("未知的本地模型类型。")
    result = dict(provider="rules",requested=provider,draft=seed,requires_review=True)
    if provider=="rules":
        return result
    # Caller supplies only fixed vocabulary and a template, never OCR or a user note.
    prompt = f"改写原句，语气{tone}，必须保留{topic}一词。原句：{seed}\n改写后："
    try:
        if provider=="ollama":
            model = _installed_model()
            response = _ollama("/api/chat",dict(model=model,stream=False,think=False,
                messages=[dict(role="system",content=INSTRUCTIONS),dict(role="user",content=prompt)],
                options=dict(temperature=0,num_predict=128),keep_alive="2m"))
            message = response.get("message")
            if not isinstance(message,dict) or message.get("tool_calls") or not response.get("done"):
                raise Unavailable("invalid_response")
            text = message.get("content")
        else:
            model = "SystemLanguageModel"
            text = _apple(prompt)
        clean = check_text(text)
        if topic not in clean or re.search(r"\d|[{}]|今天|明天|后天|下周|周[一二三四五六日]|我会|我将|一定|已经",clean):
            raise ValueError("unverified")
        result.update(provider=provider,model=model,draft=clean)
    except Unavailable as exc:
        result["fallback_reason"] = str(exc)
    except ValueError:
        result["fallback_reason"] = "review_required"
    return result
