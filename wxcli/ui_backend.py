"""CatScript UI backend.

CatScript Lite (``/var/jb/usr/bin/catscript``) exposes a local HTTP API on
127.0.0.1:5000 inside the phone.  Scripts run in the SpringBoard process and
can read the accessibility tree and inject touches.  WeChat sees ordinary
touches and paste events, not an injected dylib.

This backend uploads a small Python script, runs it, and polls a result file.
"""

from __future__ import annotations

import json
import os
import shlex
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

from .device import Device, DeviceError

CATSCRIPT_API = "http://127.0.0.1:5000/api"


class UIBackendError(RuntimeError):
    pass


class UIBackend:
    def __init__(self, cfg: Dict[str, Any], device: Device, store: Any = None):
        self.cfg = cfg
        self.device = device
        self.store = store
        self.flows = Path(__file__).with_name("ui_flows")

    # --------------------------------------------------------------- server

    def available(self) -> bool:
        code = (
            "import urllib.request,json\n"
            "try:\n"
            "    r=urllib.request.urlopen(%r,timeout=4)\n"
            "    print(r.read().decode()[:200]); print('OK')\n"
            "except Exception as e:\n"
            "    print('ERR',e)\n"
        ) % (CATSCRIPT_API + "/self/state")
        out = self.device.py(code, check=False)
        return out.strip().endswith("OK")

    # ---------------------------------------------------------------- flows

    def run_flow(self, flow: str, params: Dict[str, Any], *, timeout: float = 60.0) -> Dict[str, Any]:
        flow_path = self.flows / (flow + ".py")
        prelude_path = self.flows / "_prelude.py"
        if not flow_path.is_file() or not prelude_path.is_file():
            raise UIBackendError("unknown UI flow: %s" % flow)
        code = prelude_path.read_text(encoding="utf-8") + "\n" + flow_path.read_text(encoding="utf-8")
        return self.run_code(code, params, timeout=timeout, with_prelude=False)

    def run_code(
        self,
        code: str,
        params: Optional[Dict[str, Any]] = None,
        *,
        timeout: float = 60.0,
        with_prelude: bool = True,
    ) -> Dict[str, Any]:
        if with_prelude:
            prelude_path = self.flows / "_prelude.py"
            code = prelude_path.read_text(encoding="utf-8") + "\n" + code
        if not self.available():
            raise UIBackendError(
                "CatScript server is not reachable on the phone. "
                "Install CatScript Lite and check `launchctl list | grep catscript`."
            )

        uid = uuid.uuid4().hex[:12]
        params_path = "/tmp/wxcli_ui_%s.params.json" % uid
        out_path = "/tmp/wxcli_ui_%s.out.json" % uid
        script_path = "/tmp/wxcli_ui_%s.py" % uid
        script_name = "wxcli_%s.py" % uid

        params_json = json.dumps(params, ensure_ascii=False)
        self.device.ssh(
            "cat > %s" % shlex.quote(params_path),
            input_data=params_json.encode("utf-8"),
            check=True,
        )

        code = code.replace("__PARAMS__", repr(params_path)).replace("__OUT__", repr(out_path))
        self.device.ssh(
            "cat > %s" % shlex.quote(script_path),
            input_data=code.encode("utf-8"),
            check=True,
        )

        runner = r"""
import urllib.request, json
base = "http://127.0.0.1:5000/api"
name = %(name)r
src = open(%(script)r, "rb").read()
req = urllib.request.Request(base + "/script/" + name, data=src, method="PUT",
                             headers={"Content-Type": "text/plain"})
urllib.request.urlopen(req, timeout=10).read()
req = urllib.request.Request(base + "/script/" + name + "/run", data=b"", method="POST")
urllib.request.urlopen(req, timeout=10).read()
print("STARTED")
""" % {"name": script_name, "script": script_path}
        started = self.device.py(runner, timeout=25, check=False)
        if "STARTED" not in started:
            raise UIBackendError("CatScript refused the script: " + started.strip()[:300])

        deadline = time.time() + timeout
        while time.time() < deadline:
            time.sleep(0.6)
            proc = self.device.ssh(
                "if [ -f %s ]; then cat %s; fi" % (shlex.quote(out_path), shlex.quote(out_path)),
                check=False,
            )
            text = proc.stdout.decode("utf-8", "replace").strip()
            if text:
                try:
                    result = json.loads(text)
                except ValueError:
                    raise UIBackendError("bad UI result: " + text[:300])
                # Best-effort cleanup; keep the result until read.
                self.device.ssh(
                    "rm -f %s %s %s" % (shlex.quote(params_path), shlex.quote(script_path), shlex.quote(out_path)),
                    check=False,
                )
                return result

        # Timed out: report what the phone can see to make failures debuggable.
        try:
            tree = self.run_flow("tree", {}, timeout=15)
        except Exception:
            tree = {}
        raise UIBackendError(
            "UI flow %s timed out after %.0fs; visible roles: %s"
            % (flow, timeout, [e.get("role") for e in tree.get("elements", [])[:20]])
        )

    # ------------------------------------------------------------- actions

    def open_chat(self, chat: str) -> Dict[str, Any]:
        return self.run_flow("open_chat", {"chat": chat}, timeout=45)

    def send_text(self, chat: str, text: str) -> Dict[str, Any]:
        return self.run_flow("send_text", {"chat": chat, "text": text}, timeout=60)

    def send_image(self, chat: str, *, match: Optional[str] = None, index: int = -1) -> Dict[str, Any]:
        return self.run_flow(
            "send_image",
            {"chat": chat, "match": match, "index": index},
            timeout=60,
        )

    def send_file(
        self,
        chat: str,
        local_file: str,
        *,
        folder: Optional[str] = None,
        files_dir: Optional[str] = None,
    ) -> Dict[str, Any]:
        src = Path(local_file).expanduser()
        if not src.is_file():
            raise UIBackendError("file not found: %s" % src)
        target_dir = Path(files_dir or self.cfg.get("files_dir") or "").expanduser()
        if not str(target_dir) or str(target_dir) == ".":
            raise UIBackendError(
                "no Files-visible directory configured; run `wx setup files-dir` "
                "or pass --files-dir"
            )
        remote = str(target_dir / src.name)
        self.device.ssh("mkdir -p %s" % shlex.quote(str(target_dir)), check=False)
        self.device.push(str(src), remote)
        self.device.ssh(
            "chown mobile:mobile %s && chmod 644 %s" % (shlex.quote(remote), shlex.quote(remote)),
            check=False,
        )
        if not folder:
            folder = self.cfg.get("files_folder") or target_dir.name
        try:
            return self.run_flow(
                "send_file",
                {"chat": chat, "filename": src.name, "folder": folder},
                timeout=75,
            )
        finally:
            # Keep the file by default for debugging; callers can clean it.
            pass

    def call(self, chat: str, *, video: bool = False, dry_run: bool = True, cancel: bool = True) -> Dict[str, Any]:
        return self.run_flow(
            "call",
            {"chat": chat, "video": bool(video), "dry_run": bool(dry_run), "cancel": bool(cancel)},
            timeout=45,
        )

    def tree(self) -> Dict[str, Any]:
        return self.run_flow("tree", {}, timeout=25)
