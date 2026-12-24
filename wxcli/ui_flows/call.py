try:
    ok, how = open_chat()
    if not ok:
        done(ok=False, error="open chat failed: " + str(how))
    top = find_role("更多", max_y=0.3 * H)
    if not top:
        done(ok=False, error="chat details button not found")
    tap_e(top, 1.2)
    label = "视频通话" if P.get("video") else "语音通话"
    entry = wait_for(lambda: find_role(label), 4)
    if not entry:
        entry = find_role("音视频通话")
    if not entry:
        done(ok=False, error="no call entry on this chat", roles=roles()[:40])
    if P.get("dry_run"):
        done(ok=True, dry_run=True, entry=entry.get("role"), chat=chat_title())
    tap_e(entry, 2.0)
    # Some versions show a second sheet (voice/video).  Prefer the requested
    # one; otherwise cancel cleanly.
    second = wait_for(lambda: find_role(label), 3)
    if second:
        tap_e(second, 2.0)
    if P.get("cancel", True):
        c = wait_for(
            lambda: find_role("取消") or find_role("挂断") or find_role("我知道了"),
            5,
        )
        if c:
            tap_e(c, 0.8)
    done(ok=True, started=True, chat=chat_title(), entry=entry.get("role"))
except Exception as e:
    done(ok=False, error=repr(e))
