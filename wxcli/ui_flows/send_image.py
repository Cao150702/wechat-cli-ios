try:
    ok, how = open_chat()
    if not ok:
        done(ok=False, error="open chat failed: " + str(how))
    if not open_plus():
        done(ok=False, error="plus button not found")
    if not tap_role("照片", exact=True):
        done(ok=False, error="photo entry not found")
    pics = wait_for(
        lambda: [
            e
            for e in els()
            if (e.get("role") or "").startswith(("照片", "实况", "视频"))
        ],
        8,
    )
    if not pics:
        done(ok=False, error="no photos in picker")
    target = None
    match = P.get("match")
    if match:
        target = next((e for e in pics if match in (e.get("role") or "")), None)
    if target is None:
        idx = int(P.get("index", -1))
        target = pics[idx] if -len(pics) <= idx < len(pics) else pics[-1]
    tap_e(target, 0.8)
    if not tap_role("发送", exact=True):
        done(ok=False, error="send button not found")
    time.sleep(2.0)
    done(ok=True, chat=chat_title(), picked=target.get("role"))
except Exception as e:
    done(ok=False, error=repr(e))
