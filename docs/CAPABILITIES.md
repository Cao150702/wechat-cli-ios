# Capability matrix and test log

Everything below was exercised against one device:

- iPhone 13 mini, iOS 16.6 (20G75), Dopamine 3.0.9 rootless jailbreak
- WeChat **8.0.81** (`com.tencent.xin`)
- Host: macOS, Python 3, `frida` 17.18, Frida server `0.0.0.0:27042` on the phone
- CatScript Lite 1.8.0 on `127.0.0.1:5000`
- Network: home Wi-Fi behind a router-level proxy; no SIM card in the phone

The goal of this table is honesty, not marketing. "Verified" means the effect
was observed in WeChat's own database or UI, not merely that an API returned
`true`.

| Feature | Status | Evidence |
| --- | --- | --- |
| List chats / read messages | verified | 376 chats and their `Chat_*` tables indexed after one snapshot |
| Full-text search | verified | FTS tables plus a scan fallback return matching rows |
| Contacts / groups / members | verified | 33,867 contacts; group member XML parsed from `dbContactChatRoom` |
| File and media index | verified | `fileInfo.db` / `fileIndexInfo.db` queried; `wx files` lists real attachments |
| Download media / voice / files | verified | a 356,840-byte PDF and a 22,822-byte `.aud` pulled off the device |
| Send text | **verified delivered** | `ATTACH-CLI-4` persisted in WeChat's message DB seconds after `wx send`; UI bubble had no “正在发送” marker |
| Send voice message | **partial** | `wxcli/voice.py` now produces WeChat's SILK v3 container via `pysilk` (`0x02#!SILK_V3`, 20 ms length-prefixed frames); the tweak accepts it and returns `true`. End-to-end upload still needs a foreground test |
| Send image (existing photo) | **UI flow verified, upload incomplete** | picker selected the photo and the bubble appeared, then stuck at “上传中” ~87% |
| Send arbitrary file | **UI flow verified, upload incomplete** | 33-byte file selected via Files → 我的iPhone → folder; bubble showed, then “发送中断” |
| Voice / video call | **gating verified, not placed** | `VoipUIManager canStartVideoWithContact:` / `canForceStartVoiceWithContact:` return true; call menu opens; `--yes` path implemented but not executed end-to-end |
| Moments | not implemented | no readable local DB was found; would be UI-only |
| Live WAL tail | not supported | WCDB's WAL checksums are private; `wx` snapshots and reads a consistent copy instead |

## Environment caveats

### Media uploads

Images and files reach WeChat's composer and produce a local bubble, but the
upload does not complete on the test network. While an upload was stuck, the
router showed **no connection** to WeChat's media CDN hosts, and the phone had
no cellular fallback. The stall is therefore attributed to the network path,
not to the picker automation. Re-test on an unproxied network or with a SIM
before calling media sending “working”.

### Voice messages

WeChat stores voice as SILK v3 with a Tencent prefix:
`0x02#!SILK_V3`, followed by 20 ms frames, each prefixed with a little-endian
`uint16` length. `wxcli/voice.py` decodes any input with `ffmpeg` to 24 kHz
mono s16le, encodes with `pysilk` (`tencent=True`, which writes exactly that
container), and passes the resulting `.aud` to
`+[WeChatTweakManager sendVoiceWithUser:audPath:mp3Time:]`. A file that is
already SILK is sent unchanged.

The container is verified: generated files have the same header and frame
layout as a real WeChat voice file, and the tweak returns `true`. Delivery was
not yet observed end to end — the test message stayed at status `1` while
WeChat was backgrounded/prewarmed, and even a text message sent in that state
stayed at status `0` instead of `2`. Treat voice as unverified until it shows
status `2+` with WeChat in the foreground.

Without `silk-python`/`ffmpeg`, `send-voice` can only send an existing `.aud`.

### Calls

The UI flow opens the contact's call menu, chooses voice or video, and can
confirm. Placement is gated behind `--yes` because a real call rings another
person. Capability checks return true for human contacts and false/nil for
service accounts. The end-to-end ring was not tested.

### UI automation and SpringBoard safe mode

On this iOS 16.6 device, SpringBoard crashed twice with `SIGBUS` in
`BannerKit -[BNContentViewControllerAccessibility _axMarkupBannerVC:]` while a
notification banner was being presented and CatScript's accessibility
infrastructure was running (one crash had `catscript.dylib` loaded in
SpringBoard, the other had the CatScript daemon active). ElleKit's
`MobileSafety` then wrote `/var/mobile/.eksafemode` and the phone booted into
safe mode. Exiting safe mode is:

```bash
ssh iphone 'rm -f /var/mobile/.eksafemode; killall SpringBoard'
```

If it recurs, disable CatScript's SpringBoard hook
(`/var/jb/usr/lib/TweakInject/catscript.plist` / `catscript.dylib`) and
respring; re-enable it when you need photo/file/call UI flows. Reading and
Frida text sending do not use accessibility and are unaffected. CatScript's
daemon is respawned by its SpringBoard tweak, so killing the process alone does
not disable it.

### Read consistency

WeChat uses WCDB with encrypted-looking WAL index state; stock SQLite cannot
open the live DB directly. `wx sync` copies `MM.sqlite`, all `message_*.sqlite`,
their `-wal` and `-shm` companions, `WCDB_Contact.sqlite`, the FTS database and
the two file databases into a local cache, then opens the copies. Contacts were
initially truncated to 388 because `-shm` was omitted; including it restored
all 33,867.

Index freshness is cached for 60 seconds. Use `wx sync --refresh` to force a
new snapshot.

## Reverse-engineering notes

These are the non-obvious findings that make the tool work; they are recorded
so future maintainers do not repeat the dead ends.

- **`MessageFunctionCallRegister` is the real text send API.**
  `-[... sendTextMessageToChatId:content:completion:]` delivers and persists.
  `WeChatTweakManager +sendTextMsg:toUsrName:uiMsgType:` only inserts a local
  echo; it looked successful in the UI but never reached the server.
- **Never `spawn` WeChat with Frida.** A spawned process can come up in the
  account/login shell. Attach to a normally launched, already-running app.
- **Do not enumerate all classes.** WeChat 8.0.81 has ~122k classes; a full
  `ObjC.classes` walk crashed it with `SIGBUS`. Use targeted lookups and
  `enumerateLoadedClassesSync` with filters.
- **Image APIs crash.** `-[BaseMsgContentLogicController
  SendImageMessage:withData:ImageInfo:]` crashed WeChat twice, even on the main
  thread. The UI picker path is the stable one.
- **Group metadata.** Members live in `dbContactChatRoom` field 6 as XML;
  field 7.4 is the **owner's username**, not the group name. The display name
  comes from `dbContactRemark`.
- **Media layout.** `<md5(username)>` directories under `Img`, `ImgV2`,
  `Video`, `OpenData`, `Audio`; thumbnail `&I/...pic_thum`, HD `&i/...pic_hd`,
  voice `Audio/<md5>/<MesLocalID>.aud`.
- **UI taps need holds.** Session cells and the “+” button need ~0.3–0.35 s
  holds; a short tap is ignored. Keyboard covers “+” — search above 40% of the
  screen height.
- **Paste needs a TCC grant.** iOS 16 prompts on the first programmatic paste.
  The row is `kTCCServicePasteboard` for `com.tencent.xin` in
  `/var/mobile/Library/TCC/TCC.db`; changing `auth_value` 3→2 removes the
  prompt (a banner replaces it). This is a manual device change, not something
  `wx` does. Even with it, paste into WeChat's search/composer fields was
  unreliable in testing; the UI text flow is a fallback, and the Frida text
  path does not depend on paste.
- **`done()` must call `os._exit(0)`.** Raising `SystemExit` in a CatScript
  script leaves a blocking alert on screen.

## Re-verifying

```bash
wx status
wx sync --refresh
wx chats --all | wc -l
wx messages 文件传输助手 --limit 5
wx send 文件传输助手 "verify-$(date +%s)"
wx messages 文件传输助手 --limit 1     # look for the row
```

For UI flows, keep the phone unlocked and WeChat on the chat list first:

```bash
wx ui tree
wx send-image 文件传输助手 ~/Pictures/test.jpg
wx send-file 文件传输助手 /tmp/test.txt
wx call 文件传输助手                  # dry run, does not dial
```
