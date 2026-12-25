---
name: wechat-cli
description: Drive WeChat on the user's jailbroken iPhone from the terminal through the `wx` CLI (wechat-cli-ios). Use when the user asks to list/read/search WeChat chats or groups, look up contacts or group members, list or download files/images/voice messages, send a text/photo/file to a chat, or check/send a WeChat call. Triggers include 微信 CLI, wx 命令, 看看微信消息, 搜聊天记录, 给某人发微信, 发个文件到微信, 微信群成员.
---

# WeChat CLI (iOS)

`wx` controls the user's own WeChat account on a jailbroken iPhone over SSH.
Repository: `wechat-cli-ios` (this checkout). Configuration:
`~/.config/wxcli/config.json`. Cache (database snapshots, exports):
`~/.cache/wxcli`.

## Preconditions

- The phone must be reachable: `ssh iphone true`, unlocked, WeChat installed.
- `wx` must be installed (`pip install -e .`). If it is not on `PATH`, run it
  from the environment where you installed it (`python -m wxcli ...`), or use
  the absolute path of that environment's `wx` binary.
- Frida sending requires `frida-server` on the phone; UI flows require
  CatScript on `127.0.0.1:5000`.
- If commands fail with "unable to attach", ask the user to unlock the phone
  and open WeChat once. Never spawn WeChat through Frida.

## Reading (safe, read-only)

Run `wx status` first if anything looks off, then `wx sync` (cached 60 s).

```bash
wx chats [--all] [--kind group]
wx messages <chat> [--limit N] [--since YYYY-MM-DD] [--until ...] [--asc]
wx search <keyword> [--chat <chat>]
wx contacts [query] [--all]
wx contact <name>
wx groups [--all]
wx members <group>
wx files <chat>
wx media <chat> [--voice]
wx get <chat> <message-id> [--kind file|voice|image|video]
wx export <chat> [--format md|txt|jsonl]
```

`<chat>` accepts a display name, remark, alias, wxid, or `@chatroom` id.
Add `--json` to any command for machine-readable output.

## Sending

**Always confirm with the user before sending to a real person or group** —
state the recipient and the exact content. Sending to `文件传输助手`
(filehelper) is a safe test target and needs no confirmation. Keep volumes
low; never send bulk or unsolicited messages.

```bash
wx send <chat> "text"                 # Frida -> MessageFunctionCallRegister (fast)
wx send <chat> "text" --via ui        # UI automation (slower, more human-like)
wx send-image <chat> <path>
wx send-file <chat> <path>
wx send-voice <chat> <path.mp3> --duration N   # transcoded to SILK; WeChat must be foreground
wx call <chat> [--video] [--yes]      # dry run unless --yes
```

- Prefer `--via ui` when the user cares about not looking automated; use the
  default Frida path for speed and reliability.
- `wx send` enforces a 1.5 s + jitter interval. Do not loop it to simulate a
  conversation.
- Never place a real call without explicit confirmation; `wx call` without
  `--yes` only opens and inspects the call menu.

## Verified capability matrix

Verified: reading chats/messages/search/contacts/groups/members/files/media,
downloading media and voice files, sending text (persisted in DB).

Partial / do not promise:
- voice messages: mp3/wav/aiff is transcoded to SILK v3 (needs `silk-python`
  and `ffmpeg`), but end-to-end delivery has not been observed yet. Do not
  promise it until the message status reaches 2+ with WeChat in the foreground.
- image/file: the picker flow works, but uploads stalled on the current test
  network (“上传中/发送中断”). If the user reports this, say the network path
  to WeChat's media CDN is the likely cause, not the picker.
- calls: gating and menu verified, end-to-end ring not tested.
- moments: not implemented.

Run `wx caps` for the latest matrix.

## UI flows — operating notes

- Phone must be unlocked; WeChat should be on the chat list, not in a
  mini-program or a modal.
- Flows tap with longer holds (0.3–0.35 s); a failed flow may leave WeChat in a
  search or mini-program screen. Ask the user to返回聊天列表, or run
  `wx ui tree` to inspect.
- If a flow fails, retry once; repeated retries can leave the UI stuck.
- `wx ui screenshot` saves to the cache dir for visual diagnosis.

## Troubleshooting

| Symptom | Action |
| --- | --- |
| `unable to attach to WeChat` | Unlock phone, open WeChat, retry; check `ssh iphone 'ps aux \| grep frida'` |
| `MMServiceCenter` nil / services missing | Relaunch WeChat normally; do not Frida-spawn |
| Contacts count tiny | `wx sync --refresh` (needs `-shm`) |
| CatScript unreachable | `ssh iphone 'launchctl list \| grep -i catscript'` |
| Paste doesn't insert | iOS TCC paste grant; prefer Frida text send |
| `wx: command not found` | `python -m wxcli` from the environment where the package is installed |

Do not modify router/network settings or device TCC without the user's explicit
approval. Treat `~/.cache/wxcli` as private data; never commit or upload it.
