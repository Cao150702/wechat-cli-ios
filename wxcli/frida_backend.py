"""Frida backend: call WeChat's own in-process APIs.

Text messages go through ``MessageFunctionCallRegister`` — the same internal
send path the app uses.  Voice is transcoded to WeChat's SILK v3 container and
handed to the WeChatTweak manager.  The agent is attached for one call and
detached immediately; no long-lived hook is installed.
"""

from __future__ import annotations

import json
import os
import random
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, Optional

from .device import Device, DeviceError
from .voice import VoiceError, ensure_silk


class FridaBackendError(RuntimeError):
    pass


def _import_frida():
    try:
        import frida  # type: ignore
        return frida
    except ImportError as exc:
        raise FridaBackendError(
            "the `frida` Python package is required for the CLI backend; "
            "install it with `pip install frida` (or set WXCLI_FRIDA_PYTHON)"
        ) from exc


class FridaBackend:
    def __init__(self, cfg: Dict[str, Any], device: Device, store: Any = None):
        self.cfg = cfg
        self.device = device
        self.store = store
        self.agent_path = Path(__file__).with_name("wxagent.js")
        self.state_path = Path(cfg["cache_dir"]).expanduser() / "state.json"

    # ------------------------------------------------------------- process

    def is_running(self) -> bool:
        proc = self.device.ssh(
            "ps aux | grep 'WeChat.app/WeChat' | grep -v grep | wc -l", check=False
        )
        try:
            return int(proc.stdout.decode().strip() or "0") > 0
        except ValueError:
            return False

    def ensure_running(self, launch: bool = True) -> None:
        if self.is_running():
            return
        if not launch:
            raise FridaBackendError("WeChat is not running")
        self.device.ssh(
            "uiopen --bundleid %s >/dev/null 2>&1" % self.cfg.get("wechat_bundle", "com.tencent.xin"),
            check=False,
        )
        deadline = time.time() + 12
        while time.time() < deadline:
            if self.is_running():
                # Give the process a moment to finish initialising.
                time.sleep(1.2)
                return
            time.sleep(0.6)
        raise FridaBackendError(
            "WeChat did not start. Unlock the phone and open WeChat once, then retry."
        )

    def _lan_endpoint(self) -> str:
        """Return ``host:27042`` for the phone, deriving the IP over SSH."""
        host = str(self.cfg.get("frida_host") or "").strip()
        if not host:
            ssh_host = str(self.cfg.get("host") or "").strip()
            if re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", ssh_host):
                host = ssh_host
            else:
                # iOS has no `ipconfig` in PATH; a UDP connect asks the routing
                # table for the interface address without sending a packet.
                code = (
                    "import socket\n"
                    "s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
                    "try:\n"
                    "    s.connect(('192.0.2.1', 80))\n"
                    "except OSError:\n"
                    "    pass\n"
                    "print(s.getsockname()[0])\n"
                )
                out = self.device.py(code, check=False).strip().splitlines()
                if out and out[0] and not out[0].startswith("0."):
                    host = out[0].strip()
        if not host:
            raise FridaBackendError(
                "could not determine the phone's LAN address; set frida_host "
                "to <phone-ip>:27042 in the config"
            )
        return host if ":" in host else host + ":27042"

    def _device(self, frida):
        explicit = str(self.cfg.get("frida_host") or "").strip()
        if explicit:
            return frida.get_device_manager().add_remote_device(self._lan_endpoint())
        try:
            return frida.get_usb_device(timeout=6)
        except Exception as usb_exc:  # noqa: BLE001 - frida raises many types
            endpoint = self._lan_endpoint()
            try:
                return frida.get_device_manager().add_remote_device(endpoint)
            except Exception as lan_exc:  # noqa: BLE001
                raise FridaBackendError(
                    "no Frida transport: USB failed (%s); LAN %s failed (%s)"
                    % (usb_exc, endpoint, lan_exc)
                ) from lan_exc

    def _attach(self):
        frida = _import_frida()

        # Spawning WeChat can drop it into the account/login shell, so always
        # launch normally and attach to the already-running process.  Users who
        # explicitly need spawn can set allow_spawn in the config.
        self.ensure_running()
        device = self._device(frida)
        session = None
        last = None
        for name in ("微信", "WeChat"):
            try:
                session = device.attach(name)
                break
            except Exception as exc:  # noqa: BLE001 - frida raises many types
                last = exc
                session = None
        if session is None:
            raise FridaBackendError(
                "unable to attach to WeChat (%s). Unlock the phone, leave WeChat "
                "in the foreground once, and retry; or use --via ui." % last
            )

        source = self.agent_path.read_text(encoding="utf-8")
        script = session.create_script(source)
        script.load()
        return session, script, False

    def _call(self, method: str, *args, timeout: float = 8.0) -> Any:
        # The JS agent uses camelCase exports; keep the Python side readable.
        js_names = {
            "send_text": "sendText",
            "send_voice": "sendVoice",
            "can_call": "canCall",
            "push_chat": "pushChat",
        }
        session = script = None
        try:
            session, script, spawned = self._attach()
            fn = getattr(script.exports_sync, js_names.get(method, method), None)
            if fn is None:
                raise FridaBackendError("agent is missing export %s" % method)
            deadline = time.time() + (10.0 if spawned else 0.0)
            while True:
                try:
                    result = fn(*args)
                    break
                except Exception as exc:  # noqa: BLE001 - frida RPC errors
                    if time.time() < deadline:
                        time.sleep(0.8)
                        continue
                    raise FridaBackendError(str(exc)) from exc
            if isinstance(result, dict) and result.get("ok") is False:
                raise FridaBackendError(result.get("error") or "%s failed" % method)
            return result
        finally:
            try:
                if script is not None:
                    script.unload()
            except Exception:
                pass
            try:
                if session is not None:
                    session.detach()
            except Exception:
                pass

    # -------------------------------------------------------------- limits

    def _rate_limit(self) -> None:
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = {}
        last = float(state.get("last_send") or 0)
        min_interval = float(self.cfg.get("send_min_interval") or 0)
        jitter = float(self.cfg.get("send_jitter") or 0)
        wait = last + min_interval + random.random() * max(0.0, jitter) - time.time()
        if wait > 0:
            time.sleep(min(wait, 15.0))
        state["last_send"] = time.time()
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            self.state_path.write_text(json.dumps(state), encoding="utf-8")
        except OSError:
            pass

    # --------------------------------------------------------------- send

    def ping(self) -> Dict[str, Any]:
        return self._call("ping")

    def send_text(self, username: str, text: str) -> Dict[str, Any]:
        if not text:
            raise FridaBackendError("text is empty")
        self._rate_limit()
        return self._call("send_text", username, text, 1)

    def send_voice(self, username: str, local_file: str, duration: Optional[float] = None) -> Dict[str, Any]:
        path = Path(local_file).expanduser()
        if not path.is_file():
            raise FridaBackendError("file not found: %s" % path)
        workdir = Path(tempfile.mkdtemp(prefix="wxcli-voice-"))
        remote = None
        try:
            try:
                silk_path, silk_seconds = ensure_silk(path, workdir)
            except VoiceError as exc:
                raise FridaBackendError(str(exc)) from exc
            if duration is None:
                duration = silk_seconds or self._probe_duration(path)
            self._rate_limit()
            store_paths = None
            if self.store is not None:
                try:
                    store_paths = self.store.get_paths()
                except Exception:
                    store_paths = None
            if store_paths is None:
                store_paths = self.device.discover()
            remote_dir = store_paths.user_dir + "/tmp"
            self.device.ssh("mkdir -p %s" % remote_dir, check=False)
            remote = "%s/wxcli_%d.aud" % (remote_dir, int(time.time() * 1000))
            self.device.push(str(silk_path), remote)
            self.device.ssh(
                "chown mobile:mobile %s && chmod 644 %s" % (remote, remote), check=False
            )
            # WeChatTweak's `mp3Time:` argument is in milliseconds; passing
            # seconds produces a 1'' bubble and a duration/upload mismatch.
            return self._call("send_voice", username, remote, int(round(float(duration) * 1000)))
        finally:
            if remote:
                self.device.ssh("rm -f %s" % remote, check=False)
            shutil.rmtree(workdir, ignore_errors=True)

    @staticmethod
    def _probe_duration(path: Path) -> float:
        import subprocess

        try:
            out = subprocess.run(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=10,
            ).stdout.decode().strip()
            return float(out)
        except Exception:
            return 1.0

    # --------------------------------------------------------------- call

    def can_call(self, username: str, video: bool = False) -> Dict[str, Any]:
        return self._call("can_call", username, bool(video))

    def call(self, username: str, video: bool = False, call_type: int = 0) -> Dict[str, Any]:
        return self._call("call", username, bool(video), int(call_type))

    def push_chat(self, username: str) -> Dict[str, Any]:
        return self._call("push_chat", username)
