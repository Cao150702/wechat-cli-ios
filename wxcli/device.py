"""SSH transport and WeChat container discovery.

The phone is the source of truth.  This module deliberately keeps the remote
side dumb: it only runs small Python snippets through the device's own
python3 (installed by the jailbreak), so no helper binary has to be deployed.
"""

from __future__ import annotations

import base64
import json
import os
import shlex
import subprocess
import sys
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .config import device_cache


class DeviceError(RuntimeError):
    pass


# Files that make up the readable WeChat state.  Chat content lives in the
# numbered message shards; contacts and session metadata are separate.
DB_FILES = [
    "DB/MM.sqlite",
    "DB/WCDB_Contact.sqlite",
    "DB/WCDB_OpLog.sqlite",
    "DB/message_1.sqlite",
    "DB/message_2.sqlite",
    "DB/message_3.sqlite",
    "DB/message_4.sqlite",
    "DB/message_5.sqlite",
    "DB/message_6.sqlite",
    "DB/message_7.sqlite",
    "DB/message_8.sqlite",
    "fts/fts_message.db",
    "FileBrowse/fileInfo.db",
    "FileIndex/fileIndexInfo.db",
]


@dataclass
class WeChatPaths:
    bundle: str
    container: str
    documents: str
    user_dir: str
    db_dir: str
    version: str = ""

    def to_dict(self) -> Dict[str, str]:
        return {
            "bundle": self.bundle,
            "container": self.container,
            "documents": self.documents,
            "user_dir": self.user_dir,
            "db_dir": self.db_dir,
            "version": self.version,
        }


class Device:
    def __init__(self, cfg: Dict[str, Any], host: Optional[str] = None):
        self.cfg = cfg
        self.host = host or cfg["host"]
        self.ssh_options = list(cfg.get("ssh_options") or [])
        self.cache = device_cache(cfg)
        self.paths_file = self.cache / "paths.json"

    # ------------------------------------------------------------------ ssh

    def ssh(
        self,
        command: str,
        *,
        input_data: Optional[bytes] = None,
        timeout: int = 60,
        check: bool = True,
    ) -> subprocess.CompletedProcess:
        args = ["ssh", *self.ssh_options, self.host, command]
        try:
            proc = subprocess.run(
                args,
                input=input_data,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
            )
        except FileNotFoundError as exc:
            raise DeviceError("ssh not found; install OpenSSH client") from exc
        except subprocess.TimeoutExpired as exc:
            raise DeviceError(f"ssh timed out after {timeout}s: {command[:120]}") from exc
        if check and proc.returncode != 0:
            err = proc.stderr.decode("utf-8", "replace").strip()
            raise DeviceError(f"ssh command failed ({proc.returncode}): {err or command[:200]}")
        return proc

    def py(self, code: str, *, timeout: int = 60, check: bool = True) -> str:
        """Run a Python snippet on the device and return stdout."""
        blob = base64.b64encode(code.encode("utf-8")).decode("ascii")
        remote = "python3 -c %s" % shlex.quote(
            "import base64;exec(base64.b64decode(%r))" % blob
        )
        return self.ssh(remote, timeout=timeout, check=check).stdout.decode("utf-8", "replace")

    def push(self, local: str, remote: str, *, timeout: int = 120) -> None:
        args = ["scp", *self.ssh_options, str(local), f"{self.host}:{remote}"]
        proc = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
        if proc.returncode != 0:
            raise DeviceError(proc.stderr.decode("utf-8", "replace").strip() or "scp failed")

    def pull(self, remote: str, local: str, *, timeout: int = 300) -> None:
        Path(local).parent.mkdir(parents=True, exist_ok=True)
        args = ["scp", *self.ssh_options, f"{self.host}:{remote}", str(local)]
        proc = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
        if proc.returncode != 0:
            raise DeviceError(proc.stderr.decode("utf-8", "replace").strip() or "scp failed")

    # ------------------------------------------------------------- discovery

    def discover(self, refresh: bool = False) -> WeChatPaths:
        if not refresh and self.paths_file.is_file():
            try:
                data = json.loads(self.paths_file.read_text(encoding="utf-8"))
                paths = WeChatPaths(**data)
                if paths.user_dir and paths.db_dir:
                    return paths
            except (OSError, ValueError, TypeError):
                pass
        code = r"""
import glob, json, os, plistlib

bundle_id = "com.tencent.xin"
out = {"bundle": "", "container": "", "documents": "", "user_dir": "", "db_dir": "", "version": ""}

# App bundle and version.
for info in glob.glob("/var/containers/Bundle/Application/*/*.app/Info.plist"):
    try:
        d = plistlib.load(open(info, "rb"))
    except Exception:
        continue
    if d.get("CFBundleIdentifier") != bundle_id:
        continue
    out["bundle"] = os.path.dirname(info)
    out["version"] = d.get("CFBundleShortVersionString", "")
    break

# Data container.
for meta in glob.glob("/var/mobile/Containers/Data/Application/*/.com.apple.mobile_container_manager.metadata.plist"):
    try:
        d = plistlib.load(open(meta, "rb"))
    except Exception:
        continue
    if d.get("MCMMetadataIdentifier") != bundle_id:
        continue
    out["container"] = os.path.dirname(meta)
    out["documents"] = os.path.join(out["container"], "Documents")
    break

# Pick the user directory that holds a real DB/MM.sqlite.  There is normally
# exactly one; the largest wins if WeChat left stale hashes behind.
best = None
for db in glob.glob(os.path.join(out["documents"], "*", "DB", "MM.sqlite")):
    try:
        st = os.stat(db)
        score = (st.st_size, st.st_mtime)
    except OSError:
        continue
    if best is None or score > best[0]:
        best = (score, os.path.dirname(os.path.dirname(db)))
if best:
    out["user_dir"] = best[1]
    out["db_dir"] = os.path.join(best[1], "DB")

print(json.dumps(out))
"""
        raw = self.py(code).strip().splitlines()
        if not raw:
            raise DeviceError("failed to discover WeChat on device")
        try:
            data = json.loads(raw[-1])
        except ValueError as exc:
            raise DeviceError("unexpected discovery output: " + raw[-1][:200]) from exc
        if not data.get("user_dir"):
            raise DeviceError("WeChat data container not found; is WeChat installed?")
        paths = WeChatPaths(**data)
        self.paths_file.write_text(json.dumps(paths.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        return paths

    # -------------------------------------------------------------- snapshot

    def snapshot(self, paths: WeChatPaths, *, force: bool = False) -> Path:
        """Copy the readable DB files to the local cache (DB + WAL)."""
        dest = self.cache / "db"
        dest.mkdir(parents=True, exist_ok=True)
        manifest_path = self.cache / "manifest.json"

        candidates: List[str] = []
        for name in DB_FILES:
            candidates.append(name)
            candidates.append(name + "-wal")
            candidates.append(name + "-shm")

        # Ask the device which of the candidates exist, with mtime/size so we
        # can skip an unchanged copy.
        listing_code = (
            "import os,json\n"
            "base=%r\n"
            "names=%r\n"
            "out={}\n"
            "for n in names:\n"
            "    p=os.path.join(base,n)\n"
            "    try:\n"
            "        st=os.stat(p)\n"
            "        out[n]=[st.st_size,int(st.st_mtime)]\n"
            "    except OSError:\n"
            "        pass\n"
            "print(json.dumps(out))\n"
        ) % (paths.user_dir, candidates)
        raw = self.py(listing_code).strip().splitlines()
        remote_manifest = json.loads(raw[-1]) if raw else {}
        if not remote_manifest:
            raise DeviceError("no WeChat DB files found; is the app initialised?")

        old_manifest: Dict[str, Any] = {}
        if manifest_path.is_file():
            try:
                old_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                old_manifest = {}

        # The -shm file changes on every WAL access, so it must not take part
        # in the "unchanged?" decision.  It is copied alongside the DB when we
        # do refresh, which lets local sqlite3 read WCDB's WAL pages.
        def stable(manifest: Dict[str, Any]) -> Dict[str, Any]:
            return {k: v for k, v in manifest.items() if not k.endswith("-shm")}

        if not force and stable(old_manifest) == stable(remote_manifest):
            have_all = all(
                (dest / name).is_file() for name in remote_manifest
            )
            if have_all:
                return dest

        names = sorted(remote_manifest)
        # tar on iOS is bsdtar; a single stream keeps this to one connection.
        remote_cmd = "cd %s && tar -cf - %s" % (
            shlex.quote(paths.user_dir),
            " ".join(shlex.quote(n) for n in names),
        )
        with tempfile.TemporaryFile() as err:
            p1 = subprocess.Popen(
                ["ssh", *self.ssh_options, self.host, remote_cmd],
                stdout=subprocess.PIPE,
                stderr=err,
            )
            p2 = subprocess.Popen(
                ["tar", "-xf", "-", "-C", str(dest)],
                stdin=p1.stdout,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            if p1.stdout:
                p1.stdout.close()
            _, perr = p2.communicate()
            rc1 = p1.wait(timeout=300)
            if rc1 != 0 or p2.returncode != 0:
                err.seek(0)
                msg = err.read().decode("utf-8", "replace") + perr.decode("utf-8", "replace")
                raise DeviceError("snapshot failed: " + msg.strip()[:300])

        # Remove stale sidecars that are no longer present remotely.
        for local in dest.glob("**/*"):
            if not local.is_file():
                continue
            rel = str(local.relative_to(dest))
            if rel not in remote_manifest:
                try:
                    local.unlink()
                except OSError:
                    pass

        manifest_path.write_text(
            json.dumps(stable(remote_manifest), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return dest

    # ---------------------------------------------------------------- status

    def status(self) -> Dict[str, Any]:
        code = r"""
import json, os, subprocess

def sh(cmd):
    try:
        p = subprocess.run(cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        return p.stdout.decode("utf-8", "replace").strip()
    except Exception:
        return ""

out = {
    "hostname": sh("hostname"),
    "uptime": sh("uptime"),
    "wechat_procs": sh("ps aux | grep 'WeChat.app/WeChat' | grep -v grep | wc -l"),
    "device_name": sh("cat /var/mobile/Library/Preferences/com.apple.MobileDevice.plist 2>/dev/null | head -c 0"),
    "battery": sh("cat /var/mobile/Library/Preferences/com.apple.springboard.plist 2>/dev/null | head -c 0"),
}
try:
    out["lock_state"] = sh("cat /var/mobile/Library/Preferences/com.apple.springboard.plist >/dev/null 2>&1; echo unknown")
except Exception:
    pass
print(json.dumps(out))
"""
        raw = self.py(code).strip().splitlines()
        return json.loads(raw[-1]) if raw else {}
