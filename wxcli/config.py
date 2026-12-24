"""Configuration handling for wxcli.

A small JSON config file keeps the tool portable. Every value can also be
overridden with an environment variable, so the CLI works without a config
file at all.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict

DEFAULTS: Dict[str, Any] = {
    # `ssh <host>` must work from this machine. USB (iproxy) or a Tailscale
    # hostname both work; the tool only shells out to ssh/scp.
    "host": "iphone",
    "ssh_options": ["-o", "BatchMode=yes", "-o", "ConnectTimeout=8"],
    # Bundle id of WeChat on iOS.
    "wechat_bundle": "com.tencent.xin",
    # Where DB snapshots and indexes live.
    "cache_dir": "~/.cache/wxcli",
    # Python interpreter that has the `frida` package. Empty = current Python.
    "frida_python": "",
    # Frida endpoint when USB is unavailable, e.g. "192.168.1.20:27042".
    # Empty = try USB, then ask the phone for its Wi-Fi IP.
    "frida_host": "",
    # Directory inside a Files-visible app container used for arbitrary file
    # sending. See `wx setup files-dir`.
    "files_dir": "",
    "files_folder": "",
    # Fixed rate limit for outgoing messages (seconds, plus jitter).
    "send_min_interval": 1.5,
    "send_jitter": 2.0,
}

ENV_MAP = {
    "WXCLI_HOST": "host",
    "WXCLI_CACHE_DIR": "cache_dir",
    "WXCLI_BUNDLE": "wechat_bundle",
    "WXCLI_FRIDA_PYTHON": "frida_python",
    "WXCLI_FRIDA_HOST": "frida_host",
    "WXCLI_FILES_DIR": "files_dir",
}


def config_path() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME", "~/.config")).expanduser()
    return base / "wxcli" / "config.json"


def load_config() -> Dict[str, Any]:
    cfg = dict(DEFAULTS)
    path = config_path()
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                cfg.update({k: v for k, v in data.items() if k in DEFAULTS})
        except (OSError, ValueError):
            # A broken config should not make the CLI unusable.
            pass
    for env, key in ENV_MAP.items():
        val = os.environ.get(env)
        if val:
            cfg[key] = val
    return cfg


def save_config(cfg: Dict[str, Any]) -> Path:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    clean = {k: cfg[k] for k in DEFAULTS if k in cfg}
    path.write_text(json.dumps(clean, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def cache_root(cfg: Dict[str, Any]) -> Path:
    path = Path(cfg["cache_dir"]).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    return path


def device_cache(cfg: Dict[str, Any]) -> Path:
    safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in str(cfg["host"]))
    path = cache_root(cfg) / safe
    path.mkdir(parents=True, exist_ok=True)
    return path
