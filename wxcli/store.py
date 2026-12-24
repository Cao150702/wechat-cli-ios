"""Local mirror, index and query layer.

The phone's DB files are pulled over SSH into ``~/.cache/wxcli/<host>``.  All
queries then run locally with the standard sqlite3 module, which keeps the
phone untouched and makes repeated queries fast.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import html
import json
import re
import shutil
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .config import device_cache
from .decode import SPECIAL_USERNAMES, decode_message, preview, to_text
from .device import Device, DeviceError, WeChatPaths
from .proto import fields, string_fields

INDEX_VERSION = 3
MESSAGE_DBS = ["message_1.sqlite", "message_2.sqlite", "message_3.sqlite", "message_4.sqlite",
               "message_5.sqlite", "message_6.sqlite", "message_7.sqlite", "message_8.sqlite"]

# The snapshot keeps the phone's directory layout; map logical names to it.
DB_SUBDIR = {
    "fts_message.db": "fts",
    "fileInfo.db": "FileBrowse",
    "fileIndexInfo.db": "FileIndex",
}

MEMBER_RE = re.compile(r'<Member UserName="([^"]+)"[^>]*>(.*?)</Member>', re.S)
DISP_RE = re.compile(r"<DisplayName>(.*?)</DisplayName>", re.S)


class StoreError(RuntimeError):
    pass


@dataclass
class Chat:
    username: str
    name: str
    kind: str
    table: str
    db: str
    count: int = 0
    last_time: int = 0
    last_type: int = 0
    last_preview: str = ""
    remark: str = ""
    nick: str = ""
    alias: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "username": self.username,
            "name": self.name,
            "kind": self.kind,
            "table": self.table,
            "db": self.db,
            "count": self.count,
            "last_time": self.last_time,
            "last_iso": _iso(self.last_time),
            "last_type": self.last_type,
            "last_preview": self.last_preview,
            "remark": self.remark,
            "nick": self.nick,
            "alias": self.alias,
        }


def _iso(ts: int) -> str:
    try:
        return _dt.datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M:%S")
    except (OSError, OverflowError, ValueError):
        return ""


def kind_of(username: str) -> str:
    if username.endswith("@chatroom"):
        return "group"
    if username.startswith("gh_"):
        return "oa"
    if username.endswith("@openim"):
        return "openim"
    if username in SPECIAL_USERNAMES:
        return "special"
    if username.startswith("wxid_") or username:
        return "single"
    return "unknown"


def parse_remark(blob: Optional[bytes]) -> Dict[str, str]:
    return string_fields(blob or b"")


def parse_room(blob: Optional[bytes]) -> Dict[str, Any]:
    rec: Dict[str, Any] = {"owner": None, "count": None, "notice": None, "members": {}}
    if not blob:
        return rec
    try:
        for f, w, v in fields(blob):
            if f == 4 and w == 0:
                rec["count"] = v
            elif f == 6 and w == 2:
                xml = v.decode("utf-8", "replace")
                for m in MEMBER_RE.finditer(xml):
                    wxid = m.group(1)
                    d = DISP_RE.search(m.group(2))
                    if d:
                        rec["members"][wxid] = html.unescape(d.group(1))
            elif f == 7 and w == 2:
                for f2, w2, v2 in fields(v):
                    if f2 == 3 and w2 == 2:
                        rec["notice"] = v2.decode("utf-8", "replace")
                    elif f2 == 4 and w2 == 2:
                        # Field 7.4 is the room owner's username, not the
                        # group name.  The group name lives in dbContactRemark
                        # (nickname); keeping this as `owner` avoids mixing
                        # them up.
                        rec["owner"] = v2.decode("utf-8", "replace")
    except Exception:
        pass
    return rec


def parse_ts(value: str) -> int:
    if not value:
        return 0
    value = value.strip()
    if value.isdigit():
        num = int(value)
        return num // 1000 if num > 10_000_000_000 else num
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%m-%d %H:%M", "%m-%d"):
        try:
            dt = _dt.datetime.strptime(value, fmt)
            if "%Y" not in fmt:
                dt = dt.replace(year=_dt.datetime.now().year)
            return int(dt.timestamp())
        except ValueError:
            continue
    raise StoreError("unrecognised time: %s" % value)


class Store:
    def __init__(self, cfg: Dict[str, Any], device: Optional[Device] = None, host: Optional[str] = None):
        self.cfg = cfg
        self.device = device or Device(cfg, host=host)
        self.cache = device_cache(cfg)
        self.db_dir = self.cache / "db"
        self.index_path = self.cache / "index.json"
        self.paths: Optional[WeChatPaths] = None
        self.index: Dict[str, Any] = {}
        self._conns: Dict[str, sqlite3.Connection] = {}

    # ---------------------------------------------------------------- sync

    def sync(self, *, force: bool = False, offline: bool = False) -> None:
        if offline and self.index_path.is_file():
            self.load_index()
            return
        # Repeated commands within a minute reuse the snapshot.  WeChat writes
        # its WAL continuously, so a full re-pull on every command would be
        # needlessly slow; `--refresh` forces a fresh copy.
        if not force and self.index_path.is_file():
            try:
                data = json.loads(self.index_path.read_text(encoding="utf-8"))
                if data.get("version") == INDEX_VERSION and time.time() - int(data.get("generated", 0)) < 60:
                    self.index = data
                    return
            except (OSError, ValueError):
                pass
        self.paths = self.device.discover()
        self.device.snapshot(self.paths, force=force)
        self.build_index()
        self.load_index()

    def load_index(self) -> Dict[str, Any]:
        if not self.index_path.is_file():
            raise StoreError("no local index; run `wx sync` first")
        try:
            data = json.loads(self.index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise StoreError("index is corrupt; run `wx sync --force`") from exc
        if data.get("version") != INDEX_VERSION:
            raise StoreError("index format changed; run `wx sync --force`")
        self.index = data
        return data

    # ------------------------------------------------------------- sqlite

    def local_db_path(self, name: str) -> Path:
        return self.db_dir / DB_SUBDIR.get(name, "DB") / name

    def connect(self, name: str) -> sqlite3.Connection:
        if name in self._conns:
            return self._conns[name]
        path = self.local_db_path(name)
        if not path.is_file():
            raise StoreError("missing local DB %s; run `wx sync`" % name)
        con = sqlite3.connect(str(path))
        con.row_factory = sqlite3.Row
        self._conns[name] = con
        return con

    def close(self) -> None:
        for con in self._conns.values():
            try:
                con.close()
            except Exception:
                pass
        self._conns.clear()

    # ------------------------------------------------------------- index

    def build_index(self) -> Dict[str, Any]:
        contacts: Dict[str, Dict[str, Any]] = {}
        rooms: Dict[str, Dict[str, Any]] = {}

        con = self.connect("WCDB_Contact.sqlite")
        con.text_factory = bytes

        def load_table(table: str) -> None:
            try:
                cols = [
                    r[1].decode("utf-8", "replace") if isinstance(r[1], (bytes, bytearray)) else str(r[1])
                    for r in con.execute('PRAGMA table_info("%s")' % table)
                ]
            except sqlite3.Error:
                return
            if "userName" not in cols or "dbContactRemark" not in cols:
                return
            room_col = "dbContactChatRoom" if "dbContactChatRoom" in cols else None
            sql = 'SELECT userName, dbContactRemark%s FROM "%s"' % (
                (", " + room_col) if room_col else "",
                table,
            )
            try:
                rows = con.execute(sql).fetchall()
            except sqlite3.Error:
                return
            for row in rows:
                raw_user = row[0]
                if raw_user is None:
                    continue
                username = raw_user.decode("utf-8", "replace") if isinstance(raw_user, bytes) else str(raw_user)
                info = parse_remark(row[1] if isinstance(row[1], (bytes, bytearray)) else None)
                nick = info.get(1, "")
                alias = info.get(2, "")
                remark = info.get(3, "")
                kind = kind_of(username)
                rec = {
                    "username": username,
                    "name": remark or nick or alias or SPECIAL_USERNAMES.get(username) or username,
                    "nick": nick,
                    "remark": remark,
                    "alias": alias,
                    "kind": kind,
                }
                contacts[username] = rec
                if kind == "group" and room_col and len(row) > 2:
                    blob = row[2] if isinstance(row[2], (bytes, bytearray)) else None
                    rooms[username] = parse_room(blob)

        load_table("Friend")
        load_table("OpenIMContact")
        con.text_factory = str

        # FTS keeps a username list that includes deleted contacts.
        try:
            fts = self.connect("fts_message.db")
            for row in fts.execute("SELECT usernameid, UsrName FROM fts_username_id"):
                uid, username = row[0], row[1]
                if isinstance(username, bytes):
                    username = username.decode("utf-8", "replace")
                if username and username not in contacts:
                    kind = kind_of(username)
                    contacts[username] = {
                        "username": username,
                        "name": SPECIAL_USERNAMES.get(username, username),
                        "nick": "",
                        "remark": "",
                        "alias": "",
                        "kind": kind,
                    }
        except (sqlite3.Error, StoreError):
            pass

        md5_to_user = {hashlib.md5(u.encode("utf-8")).hexdigest(): u for u in contacts}

        chats: Dict[str, Dict[str, Any]] = {}
        for dbname in MESSAGE_DBS:
            if not self.local_db_path(dbname).is_file():
                continue
            con = self.connect(dbname)
            con.text_factory = bytes
            try:
                tables = [
                    r[0].decode("utf-8", "replace") if isinstance(r[0], (bytes, bytearray)) else str(r[0])
                    for r in con.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name GLOB 'Chat_*' AND name NOT GLOB 'ChatExt2_*'"
                    )
                ]
            except sqlite3.Error:
                continue
            for table in tables:
                suffix = table[5:]
                username = md5_to_user.get(suffix)
                if not username:
                    username = "[unknown:%s]" % suffix
                try:
                    count, last_time = con.execute(
                        'SELECT count(*), max(CreateTime) FROM "%s"' % table
                    ).fetchone()
                    last = con.execute(
                        'SELECT MesLocalID, CreateTime, Type, Des, Message, Status FROM "%s" '
                        "ORDER BY CreateTime DESC, MesLocalID DESC LIMIT 1" % table
                    ).fetchone()
                except sqlite3.Error:
                    continue
                info = contacts.get(username, {})
                kind = info.get("kind") or kind_of(username)
                name = info.get("name") or SPECIAL_USERNAMES.get(username) or username
                room = rooms.get(username)
                msg = None
                if last:
                    msg = decode_message(
                        tuple(last),
                        chat_kind=kind,
                        chat_name=name,
                        contacts=contacts,
                        room_members=(room or {}).get("members"),
                    )
                chats[username] = {
                    "username": username,
                    "name": name,
                    "kind": kind,
                    "table": table,
                    "db": dbname,
                    "count": int(count or 0),
                    "last_time": int(last_time or 0),
                    "last_type": int(last[2] or 0) if last else 0,
                    "last_preview": preview(msg) if msg else "",
                    "remark": info.get("remark", ""),
                    "nick": info.get("nick", ""),
                    "alias": info.get("alias", ""),
                }

        data = {
            "version": INDEX_VERSION,
            "generated": int(time.time()),
            "paths": self.paths.to_dict() if self.paths else {},
            "contacts": contacts,
            "rooms": {k: {kk: vv for kk, vv in v.items() if kk != "members"} | {"member_count": len(v.get("members") or {})} for k, v in rooms.items()},
            "rooms_members": {k: v.get("members", {}) for k, v in rooms.items()},
            "chats": chats,
            "md5_to_user": md5_to_user,
        }
        self.index_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self.index = data
        return data

    # ------------------------------------------------------------- lookup

    def chats(self) -> List[Chat]:
        chats = [Chat(**{k: v for k, v in c.items() if k in Chat.__dataclass_fields__}) for c in self.index.get("chats", {}).values()]
        chats.sort(key=lambda c: (c.last_time, c.count), reverse=True)
        return chats

    def contact(self, username: str) -> Dict[str, Any]:
        return self.index.get("contacts", {}).get(username, {})

    def room_members(self, username: str) -> Dict[str, str]:
        return self.index.get("rooms_members", {}).get(username, {})

    def find_chats(self, query: str) -> List[Chat]:
        if not query:
            return []
        q = query.strip()
        exact: List[Chat] = []
        loose: List[Chat] = []
        ql = q.lower()
        for c in self.chats():
            if q == c.username or q == c.table or q == c.username.split("@")[0]:
                exact.append(c)
            elif q in (c.remark, c.nick, c.alias) or ql == c.name.lower():
                exact.append(c)
            elif ql in c.name.lower() or (c.remark and ql in c.remark.lower()):
                loose.append(c)
        return exact or loose

    def resolve_chat(self, query: str) -> Chat:
        if not query:
            raise StoreError("chat is required")
        # `Chat_<md5>` or a bare table suffix.
        suffix = query[5:] if query.startswith("Chat_") else query
        if re.fullmatch(r"[0-9a-fA-F]{32}", suffix):
            username = self.index.get("md5_to_user", {}).get(suffix.lower())
            if username and username in self.index.get("chats", {}):
                return Chat(**{k: v for k, v in self.index["chats"][username].items() if k in Chat.__dataclass_fields__})
        matches = self.find_chats(query)
        if not matches:
            raise StoreError("chat not found: %s" % query)
        if len(matches) > 1:
            # Prefer an exact name match if there is one.
            exact = [c for c in matches if c.name == query or c.remark == query]
            if len(exact) == 1:
                return exact[0]
            listing = "\n".join("  %-30s %s (%s)" % (c.name, c.username, c.kind) for c in matches[:12])
            raise StoreError("ambiguous chat %r; candidates:\n%s" % (query, listing))
        return matches[0]

    # ----------------------------------------------------------- messages

    def messages(
        self,
        chat: Chat,
        *,
        limit: int = 50,
        since: Optional[str] = None,
        until: Optional[str] = None,
        search: Optional[str] = None,
        types: Optional[Iterable[int]] = None,
        ascending: bool = False,
    ) -> List[Dict[str, Any]]:
        con = self.connect(chat.db)
        con.text_factory = bytes
        where = []
        params: List[Any] = []
        if since:
            where.append("CreateTime >= ?")
            params.append(parse_ts(since))
        if until:
            where.append("CreateTime <= ?")
            params.append(parse_ts(until))
        if search:
            where.append("CAST(Message AS TEXT) LIKE ?")
            params.append("%" + search + "%")
        if types:
            types = list(types)
            where.append("Type IN (%s)" % ",".join("?" for _ in types))
            params.extend(types)
        sql = 'SELECT MesLocalID, CreateTime, Type, Des, Message, Status FROM "%s"' % chat.table
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY CreateTime %s, MesLocalID %s LIMIT ?" % (
            "ASC" if ascending else "DESC",
            "ASC" if ascending else "DESC",
        )
        params.append(max(1, int(limit)))
        try:
            rows = con.execute(sql, params).fetchall()
        except sqlite3.Error as exc:
            raise StoreError("query failed: %s" % exc) from exc
        contacts = self.index.get("contacts", {})
        members = self.room_members(chat.username)
        out = []
        for row in rows:
            out.append(
                decode_message(
                    tuple(row),
                    chat_kind=chat.kind,
                    chat_name=chat.name,
                    contacts=contacts,
                    room_members=members,
                )
            )
        if not ascending:
            out.reverse()
        return out

    def search(self, text: str, *, limit: int = 50, chat: Optional[Chat] = None) -> List[Dict[str, Any]]:
        if not text:
            raise StoreError("search text is required")
        results: List[Dict[str, Any]] = []
        seen = set()

        # Fast path: WeChat's own FTS index.  The content tables are ordinary
        # SQLite tables, so we can read them without the private tokenizer.
        try:
            fts = self.connect("fts_message.db")
            fts.text_factory = bytes
            names = {}
            try:
                for row in fts.execute("SELECT usernameid, UsrName FROM fts_username_id"):
                    uid, uname = row[0], row[1]
                    if isinstance(uname, bytes):
                        uname = uname.decode("utf-8", "replace")
                    names[uid] = uname
            except sqlite3.Error:
                pass
            for i in range(10):
                table = "fts5_message_table_%d_content" % i
                try:
                    rows = fts.execute(
                        "SELECT c0, c1, c2, c5 FROM %s WHERE c0 LIKE ? ORDER BY c1 DESC LIMIT ?" % table,
                        ("%" + text + "%", limit * 2),
                    ).fetchall()
                except sqlite3.Error:
                    continue
                for c0, c1, c2, c5 in rows:
                    body = to_text(c0)
                    if not body:
                        continue
                    uname = names.get(c5)
                    if chat and uname != chat.username:
                        continue
                    key = (uname, c2)
                    if key in seen:
                        continue
                    seen.add(key)
                    cinfo = self.index.get("chats", {}).get(uname, {})
                    results.append({
                        "chat": cinfo.get("name") or uname or "",
                        "username": uname or "",
                        "kind": cinfo.get("kind") or "",
                        "id": c2,
                        "time": c1,
                        "iso": _iso(c1),
                        "text": body,
                        "source": "fts",
                    })
        except (sqlite3.Error, StoreError):
            pass

        if results:
            results.sort(key=lambda r: r["time"] or 0, reverse=True)
            return results[:limit]

        # Fallback: scan every chat table.  Only plainly stored text matches,
        # which is the same limitation as WeChat's own search for compressed
        # rows, but keeps the command useful on devices without FTS.
        for c in self.chats():
            if chat and c.username != chat.username:
                continue
            try:
                con = self.connect(c.db)
                con.text_factory = bytes
                rows = con.execute(
                    'SELECT MesLocalID, CreateTime, Message FROM "%s" '
                    "WHERE CAST(Message AS TEXT) LIKE ? ORDER BY CreateTime DESC LIMIT ?" % c.table,
                    ("%" + text + "%", limit),
                ).fetchall()
            except sqlite3.Error:
                continue
            for local_id, ts, body in rows:
                body_text = to_text(body)
                if not body_text:
                    continue
                key = (c.username, local_id)
                if key in seen:
                    continue
                seen.add(key)
                results.append({
                    "chat": c.name,
                    "username": c.username,
                    "kind": c.kind,
                    "id": local_id,
                    "time": ts,
                    "iso": _iso(ts),
                    "text": body_text,
                    "source": "scan",
                })
            if len(results) >= limit:
                break
        results.sort(key=lambda r: r["time"] or 0, reverse=True)
        return results[:limit]

    # ------------------------------------------------------------- media

    def media(self, chat: Chat) -> List[Dict[str, Any]]:
        try:
            con = self.connect("fileIndexInfo.db")
        except StoreError:
            return []
        con.text_factory = bytes
        try:
            rows = con.execute(
                "SELECT filePath, fileSize, indexType, msgLocalId, msgtime, msgType "
                "FROM FileIndexInfoTable WHERE userName = ? ORDER BY msgtime DESC, msgLocalId DESC",
                (chat.username,),
            ).fetchall()
        except sqlite3.Error:
            return []
        out = []
        for path, size, itype, local_id, ts, mtype in rows:
            path = path.decode("utf-8", "replace") if isinstance(path, bytes) else str(path)
            kind = {
                10: "image_hd",
                11: "image_thumb",
                20: "video",
                21: "video_thumb",
                30: "file",
            }.get(int(itype or 0), "other")
            out.append({
                "path": path,
                "kind": kind,
                "size": int(size or 0),
                "id": int(local_id or 0),
                "time": int(ts or 0),
                "iso": _iso(ts or 0),
                "msg_type": int(mtype or 0),
                "remote": self.resolve_media_path(chat.username, path),
            })
        return out

    def get_paths(self) -> WeChatPaths:
        if self.paths:
            return self.paths
        data = self.index.get("paths") or {}
        if data:
            self.paths = WeChatPaths(**data)
        else:
            self.paths = self.device.discover()
        return self.paths

    def resolve_media_path(self, username: str, virtual_path: str) -> Optional[str]:
        if not virtual_path or "/" not in virtual_path:
            return None
        prefix, name = virtual_path.split("/", 1)
        digest = hashlib.md5(username.encode("utf-8")).hexdigest()
        base = None
        if prefix == "&I":
            base = "Img"
        elif prefix == "&i":
            base = "ImgV2"
        elif prefix == "&V":
            base = "Video"
        elif prefix == "&D":
            base = "OpenData"
        if not base:
            return None
        return "%s/%s/%s/%s" % (self.get_paths().user_dir, base, digest, name)

    def files(self, chat: Chat) -> List[Dict[str, Any]]:
        try:
            con = self.connect("fileInfo.db")
        except StoreError:
            return []
        con.text_factory = bytes
        try:
            rows = con.execute(
                "SELECT desTitle, fileExt, fileMD5, fileSize, fileTime, fromChatName, fromUserName, msgLocalID "
                "FROM BrowseInfoTable WHERE fromChatName = ? OR fromUserName = ? "
                "ORDER BY fileTime DESC, msgLocalID DESC",
                (chat.username, chat.username),
            ).fetchall()
        except sqlite3.Error:
            return []
        out = []
        for title, ext, md5, size, ts, chat_name, user, local_id in rows:
            def dec(v):
                return v.decode("utf-8", "replace") if isinstance(v, bytes) else (v or "")
            out.append({
                "title": dec(title),
                "ext": dec(ext),
                "md5": dec(md5),
                "size": int(size or 0),
                "time": int(ts or 0),
                "iso": _iso(ts or 0),
                "chat_name": dec(chat_name),
                "username": dec(user),
                "id": int(local_id or 0),
            })
        return out

    def voice_files(self, chat: Chat) -> List[Dict[str, Any]]:
        digest = hashlib.md5(chat.username.encode("utf-8")).hexdigest()
        remote_dir = "%s/Audio/%s" % (self.get_paths().user_dir, digest)
        proc = self.device.ssh("ls -1 %s 2>/dev/null" % remote_dir, check=False)
        out = []
        for line in proc.stdout.decode("utf-8", "replace").splitlines():
            name = line.strip()
            if not name.endswith(".aud"):
                continue
            try:
                local_id = int(name[:-4])
            except ValueError:
                local_id = 0
            out.append({
                "id": local_id,
                "name": name,
                "remote": remote_dir + "/" + name,
            })
        out.sort(key=lambda x: x["id"], reverse=True)
        return out

    # -------------------------------------------------------------- export

    def export(self, chat: Chat, *, fmt: str = "md") -> Iterable[str]:
        msgs = self.messages(chat, limit=1_000_000, ascending=True)
        if fmt == "jsonl":
            for m in msgs:
                yield json.dumps(m, ensure_ascii=False)
            return
        if fmt == "txt":
            for m in msgs:
                who = "我" if m["out"] else (m.get("sender_name") or chat.name)
                body = m.get("text") or ("[%s]" % m.get("label", ""))
                yield "[%s] %s: %s" % (m["iso"], who, body)
            return
        yield "# %s\n" % chat.name
        yield "- 用户名: `%s`\n" % chat.username
        yield "- 类型: %s\n" % chat.kind
        yield "- 消息数: %d\n\n" % len(msgs)
        for m in msgs:
            who = "我" if m["out"] else (m.get("sender_name") or chat.name)
            body = m.get("text")
            if body is None:
                body = "[%s]" % m.get("label", "")
            yield "**%s · %s**\n\n%s\n\n" % (m["iso"], who, body)
