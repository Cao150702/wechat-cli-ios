# WeChat CLI for iOS

`wx` is a command-line interface for **your own** WeChat account on a
jailbroken iPhone. It reads chats, contacts, groups, files and voice messages
straight from the on-device database, and can send text, photos, files and
(experimentally) place calls through the app's own UI.

It is built for a personal, LAN-connected test device — not for bulk
messaging, marketing, or anything that touches other people's accounts.

```
$ wx chats --all | head -5
$ wx messages 文件传输助手 --limit 3
$ wx send 文件传输助手 "hello from the terminal"
```

## How it works

Three independent backends, each with a different trade-off:

| Backend | Used for | Mechanism |
| --- | --- | --- |
| **SQLite snapshot** | reading everything | `tar` DB + WAL + SHM over SSH, query a local copy |
| **Frida agent** | sending text, capability probes | attach to the running WeChat process, call `MessageFunctionCallRegister` |
| **CatScript UI** | photos, files, calls, fallback sending | accessibility tree + injected touches in SpringBoard |

The read path never talks to WeChat's network. The write paths either call the
app's own internal send API (fast, but an injected call) or drive the normal UI
with ordinary accessibility taps (slower, closer to a person using the phone).
See [docs/CAPABILITIES.md](docs/CAPABILITIES.md) for what is verified and what
is not.

## Requirements

- A **jailbroken iPhone** with root SSH (tested: iPhone 13 mini, iOS 16.6,
  Dopamine 3 rootless).
- Python 3 in the jailbreak bootstrap (`/var/jb/usr/bin/python3`).
- `frida-server` on the phone and the `frida` Python package on the host, for
  text sending. `wx` attaches over USB and falls back to the phone's Wi-Fi IP
  when USB is unavailable (the phone must be unlocked).
- **CatScript Lite** (a jailbreak automation framework exposing a local HTTP
  API on `127.0.0.1:5000`) for UI automation. Any equivalent tool that can
  read the accessibility tree and inject touches works; `wxcli/ui_backend.py`
  is the only file that knows CatScript's API.
- WeChat installed and logged in. Tested with **WeChat 8.0.81**.
- For voice messages: `ffmpeg` on the host plus the optional `silk-python`
  encoder (`pip install -e '.[voice]'`). `wx` transcodes mp3/wav/aiff into
  WeChat's SILK v3 container; without these it can only send an existing
  `.aud`.

## Install

```bash
git clone https://github.com/Cao150702/wechat-cli-ios.git
cd wechat-cli-ios
python3 -m pip install -e '.[frida,voice]'
wx status
```

`wx` shells out to `ssh <host>` and `scp`, so set up an SSH host first:

```
# ~/.ssh/config
Host iphone
  HostName 127.0.0.1
  Port 2222            # iproxy 2222 22, or use the phone's LAN IP
  User root
```

Then run `wx sync` once; it snapshots the database and builds a local index.

## Configuration

`~/.config/wxcli/config.json` (all keys optional):

```json
{
  "host": "iphone",
  "wechat_bundle": "com.tencent.xin",
  "cache_dir": "~/.cache/wxcli",
  "frida_python": "",
  "frida_host": "",
  "files_dir": "/var/mobile/Containers/Data/Application/<APP-UUID>/Documents/wxcli",
  "files_folder": "wxcli",
  "send_min_interval": 1.5,
  "send_jitter": 2.0
}
```

Environment overrides: `WXCLI_HOST`, `WXCLI_CACHE_DIR`, `WXCLI_BUNDLE`,
`WXCLI_FRIDA_PYTHON`, `WXCLI_FRIDA_HOST`, `WXCLI_FILES_DIR`.

`frida_host` pins the Frida endpoint (for example
`192.168.1.20:27042`); leave it empty to try USB first, then the LAN address
that `wx` asks the phone for over SSH.

`files_dir` is a folder inside an app whose Documents directory is visible in
the iOS Files app (for example a file manager you installed). `wx send-file`
uploads into it and picks the file through the document picker. Run
`wx setup files-dir --list` to find candidates.

## Commands

### Reading

```bash
wx status                     # device + WeChat + backend status
wx sync                       # pull DB files and rebuild the index
wx chats                      # recent chats
wx chats --all --kind group   # every group
wx messages 张三 --limit 50
wx messages 某群 --since 2026-12-01 --until 2026-12-25
wx search 关键词 --chat 某群
wx contacts 张                # search contacts
wx contact 张三               # one contact
wx groups --all
wx members 某群
wx files 文件传输助手         # file messages
wx media 某群 --voice         # voice entries
wx get 文件传输助手 43 --kind file
wx export 某群 --format jsonl
```

### Sending

```bash
wx send 文件传输助手 "hello"
wx send 某群 "hello" --via ui       # drive the UI instead of Frida
wx send-image 张三 ~/Pictures/a.jpg
wx send-image 张三 ~/a.pdf --as-file
wx send-file 张三 ~/report.pdf
wx send-voice 张三 ~/note.mp3 --duration 3   # transcoded to SILK; keep WeChat foreground
wx call 张三 --video                 # dry run: checks the call menu
wx call 张三 --video --yes           # actually place the call
```

`send` waits `send_min_interval + random(send_jitter)` between messages. That
is deliberate friction: keep it slow, keep volumes human.

### UI helpers

```bash
wx ui tree                    # dump the accessibility tree
wx ui screenshot              # screenshot to the cache dir
wx raw "select * from Chat_xxx limit 5" --db MM.sqlite
wx caps                       # the verified/unverified matrix
```

## Status

| Feature | Status |
| --- | --- |
| Read chats / messages / search | **verified** |
| Read contacts / groups / members | **verified** (33,867 contacts indexed) |
| Read file & media index, download voice/files | **verified** |
| Send text | **verified delivered** (persisted in WeChat DB) |
| Send voice message | **partial** — SILK v3 transcoding implemented; upload still needs WeChat in the foreground |
| Send image / file | **UI flow verified**, upload stalled in the test network |
| Voice / video call | **gating verified**, call not placed end-to-end |
| Moments | not implemented |

The media upload stall is an environment issue, not a missing code path:
WeChat's CDN connections were unavailable on the test Wi-Fi (proxy-only
egress, no SIM), so bubbles stayed at “上传中/发送中断”. On a normal network
the same picker flow should complete — treat it as unverified until you see it
deliver.

UI automation has a device-stability cost: on the test iPhone, SpringBoard
crashed twice inside BannerKit's accessibility markup path while CatScript was
active, which put the phone into ElleKit safe mode. Reading and Frida sending
are unaffected. See
[docs/CAPABILITIES.md](docs/CAPABILITIES.md#ui-automation-and-springboard-safe-mode)
for the recovery commands and how to disable the UI hook.

Not implemented: Moments, mini-programs, red packets/transfers, friend
requests or friend management, group administration, and sticker sending.
The raw databases are exposed through `wx raw` for further exploration.

## Risk and ethics

This is unofficial automation against a personal account. WeChat can change
its internals at any time, and automated behaviour can get an account
restricted. Minimise that risk:

- Prefer the UI backend for anything you would not want traced to an injected
  API call. It is slower and looks like a person.
- Keep message volume low and irregular. Do not use this for spam, marketing,
  or unsolicited messages.
- Do not run it against accounts you do not own.
- The read path copies your database to your own machine; treat
  `~/.cache/wxcli` as sensitive and never commit it.

The code is provided as-is under the MIT license; you are responsible for how
you use it.

## Layout

```
wxcli/
  device.py        SSH/scp transport, DB snapshot
  store.py         local mirror, index, queries, media resolution
  decode.py        message decoding (text, XML, compressed payloads)
  proto.py         tiny protobuf reader for contact blobs
  frida_backend.py host-side Frida attach + rate limiting
  agents/          Frida agent (compiled to wxcli/wxagent.js)
  ui_backend.py    CatScript HTTP runner
  ui_flows/        accessibility-driven flows (open chat, send, call)
  cli.py           argparse commands
docs/
  SETUP.md         device + host setup in detail
  CAPABILITIES.md  what was tested, how, and what failed
tests/             offline unit tests (no device required)
```
