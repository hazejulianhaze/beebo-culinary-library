"""Zero-dependency Ollama `/api/chat` client with automatic `0 MB` idle VRAM unload."""
from __future__ import annotations

import json
import os
import re
import subprocess
import urllib.error
import urllib.request
from typing import Any

DEFAULT_OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
DEFAULT_CHEF_MODEL = os.environ.get("BEEBO_CHEF_MODEL", "chef-gemma")
FALLBACK_MODELS = ("chef-gemma", "chef-gemma:latest", "gemma4:12b", "qwen3.5:9b", "llama3.1:8b")


def extract_json_object(raw: str) -> dict[str, Any] | None:
    if not raw:
        return None
    s = raw.strip()
    s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.I)
    s = re.sub(r"\s*```$", "", s)
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    start = s.find("{")
    end = s.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(s[start : end + 1])
            if isinstance(obj, dict):
                return obj
        except Exception:
            return None
    return None


def list_ollama_models(host: str = DEFAULT_OLLAMA_HOST, timeout: float = 3.0) -> list[str]:
    req = urllib.request.Request(f"{host.rstrip('/')}/api/tags", method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return [str(m.get("name") or "") for m in (data.get("models") or []) if m.get("name")]
    except Exception:
        return []


def detect_best_model(preferred: str | None = None, host: str = DEFAULT_OLLAMA_HOST) -> str:
    models = list_ollama_models(host=host)
    if preferred and any(m == preferred or m.startswith(f"{preferred}:") for m in models):
        return preferred
    for cand in FALLBACK_MODELS:
        base = cand.split(":")[0]
        for m in models:
            if m == cand or m.startswith(f"{base}:"):
                return m
    return preferred or DEFAULT_CHEF_MODEL


def chat_json(
    system_prompt: str,
    user_prompt: str,
    *,
    model: str = DEFAULT_CHEF_MODEL,
    host: str = DEFAULT_OLLAMA_HOST,
    temperature: float = 0.0,
    keep_alive: str = "5m",
    timeout: float = 180.0,
) -> dict[str, Any] | None:
    body = json.dumps({
        "model": model,
        "stream": False,
        "think": False,
        "format": "json",
        "keep_alive": keep_alive,
        "options": {
            "temperature": temperature,
            "num_ctx": 8192,
        },
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }).encode("utf-8")
    req = urllib.request.Request(
        f"{host.rstrip('/')}/api/chat",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            content = ((payload.get("message") or {}).get("content") or "").strip()
            return extract_json_object(content)
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return None


def unload_model(model: str, host: str = DEFAULT_OLLAMA_HOST) -> None:
    """Release GPU VRAM back to 0 MB immediately when a pipeline pass finishes."""
    if not model:
        return
    try:
        body = json.dumps({"model": model, "keep_alive": 0, "messages": []}).encode("utf-8")
        req = urllib.request.Request(
            f"{host.rstrip('/')}/api/chat",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5):
            pass
    except Exception:
        try:
            subprocess.run(["ollama", "stop", model], check=False, capture_output=True, timeout=8)
        except Exception:
            pass
