# Setup

This guide assumes a jailbroken iPhone you control, on the same LAN (or USB)
as the machine running `wx`. It was written against Dopamine 3 on iOS 16.6, but
the pieces are generic: root SSH, Python 3, Frida, and CatScript.

## 1. Root SSH

Install OpenSSH from your package manager (Sileo/Zebra), then change the root
password:

```bash
ssh root@<phone-ip>
passwd
```

For USB-only access, run `iproxy 2222 22` on the host and point SSH at
`127.0.0.1:2222`. Either way, make sure this works before anything else:

```bash
ssh iphone 'uname -a; python3 -V; id'
```

The user must be `root` (uid 0) to read WeChat's container. On a rootless
jailbreak, tools live under `/var/jb`.

## 2. Device Python

`wx` runs small scripts on the phone via `python3` (plist parsing, CatScript
upload, DB discovery). Procursus/bootstrap Python works:

```bash
ssh iphone 'command -v python3 && python3 -V'
```

If it is missing, install `python3` from Sileo. `wx status` reports the
interpreter it finds.

## 3. Frida (for sending text)

Install `frida-server` on the phone (Sileo package `re.frida.server`, or the
official release binary placed in `/var/jb/usr/sbin/`). Start it:

```bash
ssh iphone '/var/jb/usr/sbin/frida-server -l 0.0.0.0:27042 >/dev/null 2>&1 &'
```

On the host:

```bash
python3 -m pip install 'frida>=17'
frida-ps -U | head          # should list the phone's processes
```

`wx` prefers the USB device and attaches to the **already running** WeChat
process. If USB is unavailable it asks the phone for its Wi-Fi address over SSH
and connects to `frida-server` on port 27042; set `frida_host` to
`<phone-ip>:27042` to pin that endpoint. Spawning is deliberately disabled: a
spawned WeChat can come up in the login shell instead of the logged-in app.

Keep the phone unlocked when sending. If attach fails, open WeChat once, then
retry.

> **Exposure warning:** starting `frida-server` on `0.0.0.0` gives anyone on the
> same network code injection into every process on the phone. Use it only on a
> trusted LAN, or bind it to `127.0.0.1` and forward the port over SSH
> (`ssh -L 27042:127.0.0.1:27042 iphone`) with `frida_host` set to
> `127.0.0.1:27042`. Stop it when you are done.

## 3b. Voice messages (optional)

`wx send-voice` transcodes mp3/wav/aiff into WeChat's SILK v3 container before
handing it to the app. Install the encoder and an audio decoder on the host:

```bash
python3 -m pip install -e '.[voice]'   # pulls silk-python
brew install ffmpeg                    # or any ffmpeg build on PATH
```

The generated file uses WeChat's exact header (`0x02#!SILK_V3`) and 20 ms
frames. Delivery still requires WeChat to be running in the foreground so its
upload services are active; a backgrounded app leaves the message at “sending”.
Without `silk-python`, an existing `.aud` can still be sent unchanged.

## 4. CatScript (for UI automation)

CatScript Lite exposes an HTTP API inside the phone:

```bash
ssh iphone 'launchctl list | grep -i catscript'
ssh iphone 'curl -s http://127.0.0.1:5000/api/self/state'
```

Scripts run in SpringBoard and use the accessibility tree. `wx` uploads a
script to `/tmp`, starts it through the API, and polls a result file. No
CatScript code is embedded in WeChat.

Permissions to check in iOS Settings:

- WeChat must allow accessibility/automation if CatScript asks for it.
- Keep WeChat logged in and past the chat list before running a UI flow.

## 5. A Files-visible folder (for arbitrary files)

`wx send-file` cannot inject an attachment; it uploads the file into an app
whose `Documents` folder is exposed in the Files app, then drives the document
picker.

Find candidates:

```bash
wx setup files-dir --list
```

That scans installed apps for `UIFileSharingEnabled` and prints bundle ids plus
container paths. Pick one with a file manager you can open, then configure:

```bash
wx setup files-dir --path /var/mobile/Containers/Data/Application/<UUID>/Documents --folder wxcli
```

The command creates the folder and writes `files_dir` / `files_folder` into
`~/.config/wxcli/config.json`. You can also set `WXCLI_FILES_DIR`.

When the picker opens, `wx` navigates **我的iPhone → <folder>**. If your
folder is elsewhere, pass `--folder`.

## 6. Paste permission (optional)

The UI flows use `catscript.sys.paste()` to fill WeChat's search box and the
composer — iOS does not allow an accessibility client to type by itself. The
first paste triggers an iOS 16 prompt; approving it once removes the prompt.
The preference lives in:

```
/var/mobile/Library/TCC/TCC.db
```

Look for `kTCCServicePasteboard` with `client = 'com.tencent.xin'`. The
prompted state is `auth_value = 3`; allowing it writes `2`. Changing this
manually requires backing up the database and restarting `tccd`. **`wx` never
modifies TCC** — do it yourself if you accept the trade-off, and keep a backup.
A banner (“已粘贴”) replaces the prompt afterwards.

Even with the grant, paste into some WeChat fields was unreliable in testing
(the field stayed empty). Text sending over Frida does not depend on paste and
is the primary path; UI text sending is the fallback.

## 7. Host install

```bash
git clone https://github.com/Cao150702/wechat-cli-ios.git
cd wechat-cli-ios
python3 -m pip install -e '.[frida,voice]'
wx setup check
wx sync
```

`wx setup check` is an alias for `wx status`; it prints the SSH host, device
info, WeChat container path, and whether Frida/CatScript are reachable.

## 8. Claude Code skill (optional)

```bash
mkdir -p ~/.claude/skills/wechat-cli
cp skill/SKILL.md ~/.claude/skills/wechat-cli/SKILL.md
```

Then ask Claude “用微信 CLI 看看最近的群消息” and the skill will drive `wx`.

## Troubleshooting

| Symptom | Cause / fix |
| --- | --- |
| `unable to attach to WeChat` | Phone locked, WeChat killed, or frida-server not running. Unlock, open WeChat, `frida-ps -U`. |
| `MMServiceCenter` returns nil | WeChat is in a degraded state after a crash. Relaunch it normally (`uiopen --bundleid com.tencent.xin`); do **not** spawn via Frida. A respring also clears it. |
| Text send “succeeds” but never arrives | You are on the tweak path. Use `wx send` (default `--via cli`), which calls `MessageFunctionCallRegister`. |
| Image/file stuck at 上传中 | WeChat's media CDN is unreachable from the current network (proxy, captive portal, no SIM). The UI flow is fine; fix the network. |
| `wx: command not found` | Install with `pip install -e .` in the repo, or run `python3 -m wxcli`. |
| `contacts` is far too small | The snapshot missed `-shm`. Run `wx sync --refresh` with the current version. |
| UI flow opens the mini-program drawer | A swipe started too low. Flows now avoid pull-down; restart CatScript and keep WeChat on the chat list. |
| `CatScript server is not reachable` | `launchctl list \| grep -i catscript`; start it or reinstall CatScript Lite. |
| Phone stuck in **Safe Mode** | SpringBoard crashed (ElleKit `MobileSafety` flags it in `/var/mobile/.eksafemode`). Exit with `ssh iphone 'rm -f /var/mobile/.eksafemode; killall SpringBoard'`. If it recurs after UI automation, disable CatScript's SpringBoard hook and respring; see [CAPABILITIES.md](CAPABILITIES.md#ui-automation-and-springboard-safe-mode). |
