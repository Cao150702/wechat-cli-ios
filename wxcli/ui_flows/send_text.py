try:
    ok, how = open_chat()
    if not ok:
        done(ok=False, error="open chat failed: " + str(how))
    field = wait_for(
        lambda: next(
            (
                e
                for e in els()
                if (e.get("role") or "") == "AXElement"
                and (e.get("center") or [0, 0])[1] > 0.3 * H
            ),
            None,
        ),
        4,
    )
    if not field:
        done(ok=False, error="input field not found")
    tap_e(field, 0.5)
    paste_text(P.get("text") or "")
    if not els():
        tap_allow()
        time.sleep(1.0)
        field = find_role("AXElement", min_y=0.3 * H)
        if field:
            tap_e(field, 0.3)
            paste_text(P.get("text") or "")
    if not tap_role("发送", exact=True):
        done(ok=False, error="send button not found (paste may have failed)")
    time.sleep(1.8)
    done(ok=True, chat=chat_title())
except Exception as e:
    done(ok=False, error=repr(e))
