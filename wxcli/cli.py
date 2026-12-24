"""Command line interface for wxcli."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import __version__
from .config import config_path, load_config, save_config
from .decode import iso_time
from .device import Device, DeviceError
from .frida_backend import FridaBackend, FridaBackendError
from .store import Chat, Store, StoreError, parse_ts
from .ui_backend import UIBackend, UIBackendError


# ---------------------------------------------------------------- output


def jprint(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def eprint(*args: Any) -> None:
    print(*args, file=sys.stderr)


def table(rows: List[List[Any]], headers: List[str]) -> None:
    widths = [len(h) for h in headers]
    str_rows = []
    for row in rows:
        cells = ["" if c is None else str(c) for c in row]
        str_rows.append(cells)
        for i, cell in enumerate(cells):
            # Rough width: CJK glyphs take two terminal cells.
            w = sum(2 if ord(ch) > 0x2E80 else 1 for ch in cell)
            widths[i] = max(widths[i], w)
    print("  ".join(h.ljust(widths[i]) for i, h in enumerate(headers)))
    print("  ".join("-" * widths[i] for i in range(len(headers))))
    for cells in str_rows:
        parts = []
        for i, cell in enumerate(cells):
            w = sum(2 if ord(ch) > 0x2E80 else 1 for ch in cell)
            parts.append(cell + " " * max(0, widths[i] - w))
        print("  ".join(parts))


# ---------------------------------------------------------------- helpers


def get_store(args: argparse.Namespace, *, sync: bool = True) -> Store:
    cfg = load_config()
    if getattr(args, "host", None):
        cfg["host"] = args.host
    store = Store(cfg)
    if sync:
        try:
            store.sync(force=getattr(args, "refresh", False), offline=getattr(args, "no_sync", False))
        except DeviceError as exc:
            raise StoreError(str(exc)) from exc
    else:
        store.load_index()
    return store


def cfg_with_args(args: argparse.Namespace) -> Dict[str, Any]:
    cfg = load_config()
    if getattr(args, "host", None):
        cfg["host"] = args.host
    return cfg


def print_chat_line(c: Chat) -> str:
    return "%-28s %-24s %-8s %7d  %s  %s" % (
        c.name[:28],
        c.username[:24],
        c.kind,
        c.count,
        iso_time(c.last_time),
        c.last_preview[:40],
    )


def chat_dict(c: Chat) -> Dict[str, Any]:
    return c.to_dict()


# ---------------------------------------------------------------- commands


def cmd_status(args: argparse.Namespace) -> int:
    cfg = cfg_with_args(args)
    device = Device(cfg)
    paths = None
    try:
        paths = device.discover()
    except DeviceError as exc:
        eprint("device: ERROR", exc)
    info: Dict[str, Any] = {"host": cfg["host"], "version": __version__}
    if paths:
        info.update(
            {
                "wechat_version": paths.version,
                "container": paths.container,
                "user_dir": paths.user_dir,
            }
        )
    try:
        store = Store(cfg, device)
        store.sync(force=args.refresh, offline=args.no_sync)
        info["chats"] = len(store.index.get("chats", {}))
        info["contacts"] = len(store.index.get("contacts", {}))
        info["index_time"] = iso_time(store.index.get("generated", 0))
    except (StoreError, DeviceError) as exc:
        info["index_error"] = str(exc)
    try:
        from .frida_backend import _import_frida

        _import_frida()
        info["frida"] = "available"
    except Exception as exc:  # noqa: BLE001
        info["frida"] = "missing: %s" % exc
    try:
        ui = UIBackend(cfg, device)
        info["catscript"] = "available" if ui.available() else "unreachable"
    except Exception as exc:  # noqa: BLE001
        info["catscript"] = "error: %s" % exc
    if args.json:
        jprint(info)
    else:
        for key, value in info.items():
            print("%-16s %s" % (key + ":", value))
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    cfg = cfg_with_args(args)
    store = Store(cfg)
    try:
        store.sync(force=args.refresh, offline=False)
    except (DeviceError, StoreError) as exc:
        eprint("sync failed:", exc)
        return 1
    print(
        "synced %s: %d chats, %d contacts"
        % (store.cache, len(store.index.get("chats", {})), len(store.index.get("contacts", {})))
    )
    return 0


def cmd_chats(args: argparse.Namespace) -> int:
    store = get_store(args)
    chats = store.chats()
    if args.kind:
        chats = [c for c in chats if c.kind == args.kind]
    if not args.all:
        chats = chats[: args.limit]
    if args.json:
        jprint([chat_dict(c) for c in chats])
        return 0
    rows = [[c.name, c.username, c.kind, c.count, iso_time(c.last_time), c.last_preview] for c in chats]
    table(rows, ["name", "username", "kind", "msgs", "last", "preview"])
    return 0


def cmd_messages(args: argparse.Namespace) -> int:
    store = get_store(args)
    chat = store.resolve_chat(args.chat)
    types = args.type or None
    msgs = store.messages(
        chat,
        limit=args.limit,
        since=args.since,
        until=args.until,
        search=args.search,
        types=types,
        ascending=args.asc,
    )
    if args.json:
        jprint({"chat": chat_dict(chat), "messages": msgs})
        return 0
    print("# %s (%s, %d messages)" % (chat.name, chat.username, chat.count))
    for m in msgs:
        who = "我" if m["out"] else (m.get("sender_name") or chat.name)
        body = m.get("text")
        if body is None:
            body = "[%s]" % m.get("label", "")
        print("[%s] %s: %s" % (m["iso"], who, body.replace("\n", " ")))
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    store = get_store(args)
    chat = store.resolve_chat(args.chat) if args.chat else None
    results = store.search(args.text, limit=args.limit, chat=chat)
    if args.json:
        jprint(results)
        return 0
    for r in results:
        print("[%s] %s (%s): %s" % (r["iso"], r["chat"], r["username"], r["text"].replace("\n", " ")[:200]))
    return 0


def cmd_contacts(args: argparse.Namespace) -> int:
    store = get_store(args)
    contacts = store.index.get("contacts", {})
    items = []
    q = (args.query or "").lower()
    for u, c in contacts.items():
        if q and q not in (c.get("name", "") + u + c.get("remark", "") + c.get("nick", "") + c.get("alias", "")).lower():
            continue
        items.append(c)
    items.sort(key=lambda c: (c.get("name") or "").lower())
    if not args.all:
        items = items[: args.limit]
    if args.json:
        jprint(items)
        return 0
    rows = [[c.get("name"), c.get("username"), c.get("kind"), c.get("remark"), c.get("nick"), c.get("alias")] for c in items]
    table(rows, ["name", "username", "kind", "remark", "nick", "alias"])
    return 0


def cmd_contact(args: argparse.Namespace) -> int:
    store = get_store(args)
    matches = store.find_chats(args.query)
    # Also look through all contacts, not only chats with messages.
    q = args.query.lower()
    for u, c in store.index.get("contacts", {}).items():
        if q in (c.get("name", "") + u + c.get("remark", "") + c.get("nick", "") + c.get("alias", "")).lower():
            matches.append(Chat(username=u, name=c.get("name") or u, kind=c.get("kind") or "single", table="", db=""))
    if not matches:
        eprint("not found:", args.query)
        return 1
    seen = set()
    rows = []
    for c in matches:
        if c.username in seen:
            continue
        seen.add(c.username)
        info = store.contact(c.username)
        rows.append([c.username, info.get("name") or c.name, info.get("kind"), info.get("remark"), info.get("nick"), info.get("alias")])
    if args.json:
        jprint([{"username": r[0], "name": r[1], "kind": r[2], "remark": r[3], "nick": r[4], "alias": r[5]} for r in rows])
    else:
        table(rows, ["username", "name", "kind", "remark", "nick", "alias"])
    return 0


def cmd_groups(args: argparse.Namespace) -> int:
    args.kind = "group"
    return cmd_chats(args)


def cmd_members(args: argparse.Namespace) -> int:
    store = get_store(args)
    chat = store.resolve_chat(args.chat)
    if chat.kind != "group":
        eprint("not a group:", chat.name)
        return 1
    members = store.room_members(chat.username)
    contacts = store.index.get("contacts", {})
    rows = []
    for u, display in members.items():
        info = contacts.get(u, {})
        rows.append([u, display, info.get("remark") or info.get("nick") or ""])
    rows.sort(key=lambda r: r[1] or r[0])
    if args.json:
        jprint([{"username": u, "name": d, "contact_name": n} for u, d, n in rows])
    else:
        table(rows, ["username", "group name", "contact name"])
    return 0


def cmd_media(args: argparse.Namespace) -> int:
    store = get_store(args)
    chat = store.resolve_chat(args.chat)
    items = store.media(chat)
    if args.voice:
        items = store.voice_files(chat)
    if args.limit:
        items = items[: args.limit]
    if args.json:
        jprint({"chat": chat_dict(chat), "items": items})
        return 0
    if args.voice:
        rows = [[i["id"], i["name"], i["remote"]] for i in items]
        table(rows, ["id", "file", "remote"])
    else:
        rows = [[i["id"], i["iso"], i["kind"], i["size"], i["path"], i["remote"] or ""] for i in items]
        table(rows, ["id", "time", "kind", "size", "path", "remote"])
    return 0


def cmd_files(args: argparse.Namespace) -> int:
    store = get_store(args)
    chat = store.resolve_chat(args.chat)
    items = store.files(chat)
    if args.limit:
        items = items[: args.limit]
    if args.json:
        jprint({"chat": chat_dict(chat), "items": items})
        return 0
    rows = [[i["id"], i["iso"], i["title"], i["ext"], i["size"], i["md5"]] for i in items]
    table(rows, ["id", "time", "title", "ext", "size", "md5"])
    return 0


def cmd_get(args: argparse.Namespace) -> int:
    store = get_store(args)
    chat = store.resolve_chat(args.chat)
    local_id = int(args.id)
    outdir = Path(args.out or ".").expanduser()
    outdir.mkdir(parents=True, exist_ok=True)

    remote = None
    name = None
    kind = args.kind
    if kind in ("auto", "media", "image", "video", "file"):
        for item in store.media(chat):
            if item["id"] == local_id and (kind in ("auto", "media") or item["kind"] == kind or (kind == "file" and item["kind"] == "file")):
                remote, name = item.get("remote"), os.path.basename(item["path"])
                break
    if remote is None and kind in ("auto", "voice"):
        for item in store.voice_files(chat):
            if item["id"] == local_id:
                remote, name = item["remote"], item["name"]
                break
    if remote is None:
        # Last resort: look for <id>.<ext> under the message storage roots.
        paths = store.get_paths()
        pattern = "%s/OpenData/*/%d.*" % (paths.user_dir, local_id)
        proc = store.device.ssh("ls -1 %s 2>/dev/null | head -1" % pattern, check=False)
        candidate = proc.stdout.decode().strip()
        if candidate:
            remote, name = candidate, os.path.basename(candidate)
    if not remote or not name:
        eprint("no downloadable media/file with id", local_id)
        return 1
    local = outdir / name
    store.device.pull(remote, str(local))
    print(local)
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    store = get_store(args)
    if args.all:
        chats = store.chats()
    else:
        if not args.chat:
            eprint("give a chat or --all")
            return 1
        chats = [store.resolve_chat(args.chat)]
    out = Path(args.out).expanduser() if args.out else None
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        fh = out.open("w", encoding="utf-8")
    else:
        fh = sys.stdout
    try:
        for c in chats:
            if args.all and fh is sys.stdout:
                print("===== %s (%s) =====" % (c.name, c.username))
            for line in store.export(c, fmt=args.format):
                fh.write(line.rstrip("\n") + "\n")
    finally:
        if out:
            fh.close()
            print(out)
    return 0


def cmd_send(args: argparse.Namespace) -> int:
    store = get_store(args)
    chat = store.resolve_chat(args.chat)
    if chat.username.startswith("[unknown:"):
        eprint("cannot send: chat has no resolved username")
        return 1
    cfg = cfg_with_args(args)
    if args.via == "ui":
        ui = UIBackend(cfg, store.device, store)
        try:
            result = ui.send_text(chat.name, args.text)
        except UIBackendError as exc:
            eprint("UI send failed:", exc)
            return 1
        if not result.get("ok"):
            eprint("UI send failed:", result)
            return 1
        print("sent (ui) to %s" % chat.name)
        return 0
    backend = FridaBackend(cfg, store.device, store)
    try:
        backend.send_text(chat.username, args.text)
    except FridaBackendError as exc:
        eprint("CLI send failed:", exc)
        return 1
    print("sent (cli) to %s -> %s" % (chat.name, chat.username))
    return 0


def cmd_send_voice(args: argparse.Namespace) -> int:
    store = get_store(args)
    chat = store.resolve_chat(args.chat)
    cfg = cfg_with_args(args)
    backend = FridaBackend(cfg, store.device, store)
    try:
        result = backend.send_voice(chat.username, args.file, args.duration)
    except (FridaBackendError, DeviceError) as exc:
        eprint("voice send failed:", exc)
        return 1
    if not result.get("ok", True):
        eprint("voice send failed:", result)
        return 1
    print("sent voice to %s -> %s" % (chat.name, chat.username))
    return 0


def cmd_send_image(args: argparse.Namespace) -> int:
    store = get_store(args)
    chat = store.resolve_chat(args.chat)
    cfg = cfg_with_args(args)
    if args.file:
        if not args.as_file:
            eprint(
                "sending an arbitrary local image into WeChat's photo picker needs a "
                "PhotoKit import helper; use --as-file to send it as a file, or "
                "--match/--index to pick an existing photo."
            )
            return 2
        args.folder = args.folder
        return cmd_send_file(args)
    ui = UIBackend(cfg, store.device, store)
    try:
        result = ui.send_image(chat.name, match=args.match, index=args.index)
    except UIBackendError as exc:
        eprint("image send failed:", exc)
        return 1
    if not result.get("ok"):
        eprint("image send failed:", result)
        return 1
    print("sent image (ui) to %s: %s" % (chat.name, result.get("picked")))
    return 0


def cmd_send_file(args: argparse.Namespace) -> int:
    store = get_store(args)
    chat = store.resolve_chat(args.chat)
    cfg = cfg_with_args(args)
    if args.files_dir:
        cfg["files_dir"] = args.files_dir
    if args.folder:
        cfg["files_folder"] = args.folder
    ui = UIBackend(cfg, store.device, store)
    try:
        result = ui.send_file(
            chat.name,
            args.file,
            folder=args.folder or cfg.get("files_folder"),
            files_dir=args.files_dir or cfg.get("files_dir"),
        )
    except (UIBackendError, DeviceError) as exc:
        eprint("file send failed:", exc)
        return 1
    if not result.get("ok"):
        eprint("file send failed:", result)
        return 1
    print("sent file (ui) to %s: %s" % (chat.name, result.get("file")))
    return 0


def cmd_call(args: argparse.Namespace) -> int:
    store = get_store(args)
    chat = store.resolve_chat(args.chat)
    cfg = cfg_with_args(args)
    # Capability check first: it is read-only and tells us whether WeChat will
    # even allow a call with this contact.
    backend = FridaBackend(cfg, store.device, store)
    try:
        check = backend.can_call(chat.username, video=args.video)
    except FridaBackendError as exc:
        eprint("call capability check failed:", exc)
        return 1
    if not check.get("ok") or not check.get("can"):
        eprint("WeChat reports this contact cannot be called:", check)
        return 1
    ui = UIBackend(cfg, store.device, store)
    dry_run = not args.yes
    try:
        result = ui.call(chat.name, video=args.video, dry_run=dry_run, cancel=not args.no_cancel)
    except UIBackendError as exc:
        eprint("call UI flow failed:", exc)
        return 1
    if not result.get("ok"):
        eprint("call UI flow failed:", result)
        return 1
    if dry_run:
        print("call entry present: %s (use --yes to place the call)" % result.get("entry"))
    else:
        print("call started (and %s): %s" % ("cancelled" if not args.no_cancel else "not cancelled", chat.name))
    return 0


def cmd_ui(args: argparse.Namespace) -> int:
    cfg = cfg_with_args(args)
    device = Device(cfg)
    ui = UIBackend(cfg, device)
    if args.ui_cmd == "tree":
        try:
            result = ui.tree()
        except UIBackendError as exc:
            eprint(exc)
            return 1
        jprint(result)
        return 0
    if args.ui_cmd == "screenshot":
        out = Path(args.out or "wxcli-screen.png").expanduser()
        shot = "/tmp/wxcli_screen_%d.png" % int(time.time())
        params = {"screenshot": shot}
        try:
            ui.run_flow("tree", params, timeout=25)
        except UIBackendError as exc:
            eprint(exc)
            return 1
        device.pull(shot, str(out))
        print(out)
        return 0
    eprint("unknown ui command")
    return 1


def cmd_raw(args: argparse.Namespace) -> int:
    store = get_store(args)
    con = store.connect(args.db)
    con.text_factory = bytes
    try:
        cur = con.execute(args.sql)
        rows = cur.fetchall()
    except Exception as exc:  # noqa: BLE001
        eprint("query failed:", exc)
        return 1
    out = []
    for row in rows:
        out.append([
            v.decode("utf-8", "replace") if isinstance(v, (bytes, bytearray)) else v for v in row
        ])
    if args.json:
        jprint(out)
    else:
        for row in out:
            print("\t".join("" if v is None else str(v) for v in row))
    return 0


def cmd_caps(args: argparse.Namespace) -> int:
    caps = [
        ["read chats/messages/search", "verified", "SQLite snapshot over SSH"],
        ["read contacts/groups/members", "verified", "WCDB_Contact + protobuf"],
        ["read files/media index", "verified", "fileInfo.db / fileIndexInfo.db"],
        ["download media/voice", "verified", "md5(username) path mapping"],
        ["send text", "verified (delivered)", "MessageFunctionCallRegister via Frida"],
        ["send voice message", "partial: API accepts, .aud is not SILK", "WeChatTweak sendVoiceWithUser"],
        ["send image (existing photo)", "flow verified; upload stalled in test network", "CatScript photo picker"],
        ["send file (arbitrary)", "flow verified; upload stalled in test network", "Files-visible folder + CatScript"],
        ["voice/video call", "gating verified; call not placed end-to-end", "VoipUIManager canStart + CatScript"],
        ["moments", "not implemented", "no readable DB found; UI-only future work"],
        ["live WAL tail", "not supported; snapshot only", "WCDB private WAL checksums"],
    ]
    if args.json:
        jprint([{"feature": a, "status": b, "backend": c} for a, b, c in caps])
    else:
        table(caps, ["feature", "status", "backend"])
    return 0


def cmd_setup(args: argparse.Namespace) -> int:
    cfg = cfg_with_args(args)
    if args.setup_cmd == "check":
        return cmd_status(args)
    if args.setup_cmd == "files-dir":
        device = Device(cfg)
        if args.list or not args.path:
            code = r"""
import glob, json, os, plistlib
apps = {}
for info in glob.glob("/var/containers/Bundle/Application/*/*.app/Info.plist"):
    try:
        d = plistlib.load(open(info, "rb"))
    except Exception:
        continue
    bid = d.get("CFBundleIdentifier")
    if bid:
        apps[bid] = d.get("CFBundleDisplayName") or d.get("CFBundleName") or bid
out = []
for meta in glob.glob("/var/mobile/Containers/Data/Application/*/.com.apple.mobile_container_manager.metadata.plist"):
    try:
        d = plistlib.load(open(meta, "rb"))
    except Exception:
        continue
    bid = d.get("MCMMetadataIdentifier")
    docs = os.path.join(os.path.dirname(meta), "Documents")
    if not os.path.isdir(docs):
        continue
    out.append({"bundle": bid, "name": apps.get(bid, bid), "documents": docs})
print(json.dumps(out, ensure_ascii=False))
"""
            data = json.loads(device.py(code).strip().splitlines()[-1])
            # Only apps that expose a Documents folder are candidates; the
            # Files app decides visibility itself, so list all of them.
            data.sort(key=lambda x: x.get("name") or "")
            if args.json:
                jprint(data)
            else:
                table(
                    [[d["name"], d["bundle"], d["documents"]] for d in data[:80]],
                    ["app", "bundle", "documents"],
                )
                eprint("\nPick one that appears in Files, then run: wx setup files-dir --path <documents> --folder <Files name>")
            if not args.path:
                return 0
        if not args.path:
            eprint("--path is required")
            return 1
        cfg["files_dir"] = args.path
        if args.folder:
            cfg["files_folder"] = args.folder
        path = save_config(cfg)
        print("saved", path)
        print("files_dir =", cfg["files_dir"], "files_folder =", cfg.get("files_folder") or "(basename)")
        return 0
    eprint("unknown setup command")
    return 1


# ---------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="wx",
        description="WeChat CLI for a jailbroken iPhone (read DB over SSH, send via WeChat's own APIs or UI automation).",
    )
    p.add_argument("--host", help="ssh host (default: config or 'iphone')")
    p.add_argument("--no-sync", action="store_true", help="use the existing local index without pulling the DB")
    p.add_argument("--refresh", action="store_true", help="force a fresh DB snapshot")
    p.add_argument("--json", action="store_true", help="JSON output")
    p.add_argument("--version", action="version", version="wxcli " + __version__)

    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("status", help="show device, WeChat and backend status")
    sp.set_defaults(func=cmd_status)

    sp = sub.add_parser("sync", help="pull WeChat DB files and rebuild the index")
    sp.set_defaults(func=cmd_sync)

    sp = sub.add_parser("chats", help="list chats")
    sp.add_argument("-n", "--limit", type=int, default=30)
    sp.add_argument("--all", action="store_true")
    sp.add_argument("--kind", choices=["single", "group", "oa", "openim", "special"])
    sp.set_defaults(func=cmd_chats)

    sp = sub.add_parser("messages", help="read messages from a chat")
    sp.add_argument("chat")
    sp.add_argument("-n", "--limit", type=int, default=50)
    sp.add_argument("--since")
    sp.add_argument("--until")
    sp.add_argument("--search")
    sp.add_argument("--type", type=int, action="append", help="message type filter (repeatable)")
    sp.add_argument("--asc", action="store_true", help="oldest first")
    sp.set_defaults(func=cmd_messages)

    sp = sub.add_parser("search", help="search messages")
    sp.add_argument("text")
    sp.add_argument("--chat", help="limit to one chat")
    sp.add_argument("-n", "--limit", type=int, default=50)
    sp.set_defaults(func=cmd_search)

    sp = sub.add_parser("contacts", help="list or search contacts")
    sp.add_argument("query", nargs="?")
    sp.add_argument("-n", "--limit", type=int, default=50)
    sp.add_argument("--all", action="store_true")
    sp.set_defaults(func=cmd_contacts)

    sp = sub.add_parser("contact", help="show a contact")
    sp.add_argument("query")
    sp.set_defaults(func=cmd_contact)

    sp = sub.add_parser("groups", help="list group chats")
    sp.add_argument("-n", "--limit", type=int, default=100)
    sp.add_argument("--all", action="store_true")
    sp.set_defaults(func=cmd_groups)

    sp = sub.add_parser("members", help="list group members")
    sp.add_argument("chat")
    sp.set_defaults(func=cmd_members)

    sp = sub.add_parser("media", help="list media entries for a chat")
    sp.add_argument("chat")
    sp.add_argument("-n", "--limit", type=int, default=50)
    sp.add_argument("--voice", action="store_true", help="list voice files instead")
    sp.set_defaults(func=cmd_media)

    sp = sub.add_parser("files", help="list file messages for a chat")
    sp.add_argument("chat")
    sp.add_argument("-n", "--limit", type=int, default=50)
    sp.set_defaults(func=cmd_files)

    sp = sub.add_parser("get", help="download one media/voice/file by message id")
    sp.add_argument("chat")
    sp.add_argument("id", type=int)
    sp.add_argument("-o", "--out", help="output directory")
    sp.add_argument("--kind", default="auto", choices=["auto", "media", "image", "video", "file", "voice"])
    sp.set_defaults(func=cmd_get)

    sp = sub.add_parser("export", help="export messages")
    sp.add_argument("chat", nargs="?")
    sp.add_argument("--all", action="store_true")
    sp.add_argument("-o", "--out")
    sp.add_argument("--format", default="md", choices=["md", "txt", "jsonl"])
    sp.set_defaults(func=cmd_export)

    sp = sub.add_parser("send", help="send a text message")
    sp.add_argument("chat")
    sp.add_argument("text")
    sp.add_argument("--via", choices=["cli", "ui"], default="cli")
    sp.set_defaults(func=cmd_send)

    sp = sub.add_parser("send-voice", help="send a voice message (experimental: mp3 is not transcoded to SILK)")
    sp.add_argument("chat")
    sp.add_argument("file")
    sp.add_argument("--duration", type=float)
    sp.set_defaults(func=cmd_send_voice)

    sp = sub.add_parser("send-image", help="send an image via the photo picker (upload needs WeChat CDN access)")
    sp.add_argument("chat")
    sp.add_argument("-f", "--file", help="local image file (use --as-file)")
    sp.add_argument("--as-file", action="store_true")
    sp.add_argument("--match", help="pick a photo whose row contains this text")
    sp.add_argument("--index", type=int, default=-1)
    sp.add_argument("--files-dir")
    sp.add_argument("--folder")
    sp.set_defaults(func=cmd_send_image)

    sp = sub.add_parser("send-file", help="send an arbitrary file through the Files picker (upload needs WeChat CDN access)")
    sp.add_argument("chat")
    sp.add_argument("file")
    sp.add_argument("--files-dir")
    sp.add_argument("--folder")
    sp.set_defaults(func=cmd_send_file)

    sp = sub.add_parser("call", help="place a voice/video call (UI)")
    sp.add_argument("chat")
    sp.add_argument("--video", action="store_true")
    sp.add_argument("--yes", action="store_true", help="actually place the call")
    sp.add_argument("--no-cancel", action="store_true")
    sp.set_defaults(func=cmd_call)

    sp = sub.add_parser("ui", help="CatScript UI helpers")
    ui_sub = sp.add_subparsers(dest="ui_cmd", required=True)
    spp = ui_sub.add_parser("tree")
    spp.set_defaults(func=cmd_ui)
    spp = ui_sub.add_parser("screenshot")
    spp.add_argument("-o", "--out")
    spp.set_defaults(func=cmd_ui)

    sp = sub.add_parser("raw", help="run a read-only SQL query on a local DB")
    sp.add_argument("sql")
    sp.add_argument("--db", default="MM.sqlite")
    sp.set_defaults(func=cmd_raw)

    sp = sub.add_parser("caps", help="show the verified capability matrix")
    sp.set_defaults(func=cmd_caps)

    sp = sub.add_parser("setup", help="inspect/setup device-side prerequisites")
    setup_sub = sp.add_subparsers(dest="setup_cmd", required=True)
    spp = setup_sub.add_parser("check")
    spp.set_defaults(func=cmd_setup)
    spp = setup_sub.add_parser("files-dir")
    spp.add_argument("--list", action="store_true")
    spp.add_argument("--path")
    spp.add_argument("--folder")
    spp.set_defaults(func=cmd_setup)

    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except StoreError as exc:
        eprint("error:", exc)
        return 1
    except DeviceError as exc:
        eprint("device error:", exc)
        return 1
    except KeyboardInterrupt:
        eprint("interrupted")
        return 130


if __name__ == "__main__":
    sys.exit(main())
