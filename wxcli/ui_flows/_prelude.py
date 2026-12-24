# Shared helpers for CatScript UI flows (runs on the iPhone).
import catscript, json, os, time

try:
    W, H = catscript.screen.size()
except Exception:
    W, H = 1125, 2436

P = json.load(open(__PARAMS__))
OUT = __OUT__


def done(**kw):
    kw.setdefault("ok", True)
    try:
        with open(OUT, "w") as f:
            json.dump(kw, f, ensure_ascii=False)
    except Exception:
        pass
    print("WXCLI_DONE")
    # Exit the interpreter immediately.  Raising SystemExit makes CatScript
    # show a blocking error alert on screen, which breaks every later tap.
    os._exit(0)


def els():
    try:
        return catscript.ui.elements()
    except Exception:
        return []


def roles():
    return [e.get("role") or "" for e in els()]


def find_role(sub, exact=False, startswith=False, max_y=None, min_y=None):
    for e in els():
        r = e.get("role") or ""
        if exact:
            ok = r == sub
        elif startswith:
            ok = r.startswith(sub)
        else:
            ok = sub in r
        if not ok:
            continue
        c = e.get("center") or [0, 0]
        if max_y is not None and c[1] > max_y:
            continue
        if min_y is not None and c[1] < min_y:
            continue
        return e
    return None


def tap_e(e, delay=0.6, hold=0.15):
    if not e:
        return False
    x, y = e["center"][0], e["center"][1]
    catscript.touch.down(x, y)
    time.sleep(hold)
    catscript.touch.up()
    time.sleep(delay)
    return True


def tap_role(sub, **kw):
    return tap_e(find_role(sub, **kw))


def wait_for(fn, timeout=6, interval=0.4):
    end = time.time() + timeout
    while time.time() < end:
        try:
            v = fn()
            if v:
                return v
        except Exception:
            pass
        time.sleep(interval)
    return None


def ensure_front():
    try:
        front = catscript.app.front()
    except Exception:
        front = ""
    if front != "com.tencent.xin":
        try:
            catscript.sys.execute("uiopen --bundleid com.tencent.xin")
        except Exception:
            pass
        time.sleep(2.5)


def back_to_root(max_tries=8):
    for _ in range(max_tries):
        r = roles()
        if "微信" in r and "通讯录" in r:
            return True
        b = find_role("返回", startswith=True, max_y=0.15 * H)
        if not b:
            break
        tap_e(b, 0.9)
    r = roles()
    return "微信" in r and "通讯录" in r


def tap_allow():
    # iOS 16 "paste from 主屏幕" alert: allow button is the left half of the
    # centered alert.  Coordinates scale with the screen.
    catscript.touch.down(int(W * 0.18), int(H * 0.289))
    time.sleep(0.08)
    catscript.touch.up()
    time.sleep(0.8)


def paste_text(text):
    catscript.sys.paste(text)
    time.sleep(1.0)
    if not els():
        tap_allow()
        time.sleep(0.8)


def chat_title():
    for e in els():
        c = e.get("center") or [0, 0]
        r = e.get("role") or ""
        if c[1] < 0.15 * H and r and not r.startswith("返回") and r != "更多":
            return r
    return ""


def open_chat():
    name = P.get("chat") or ""
    ensure_front()
    # A previous flow may have opened the mini-program drawer ("最近/搜索小程序").
    r = roles()
    if any("小程序" in x for x in r):
        tap_role("微信", startswith=True, min_y=0.9 * H)
        time.sleep(1.2)
    # A previous failed flow may have left WeChat's or the system's file
    # picker open.
    for _ in range(3):
        r = roles()
        if "选择文件" in r or ("取消" in r and ("浏览" in r or "最近项目" in r or "我的iPhone" in r)):
            tap_role("取消", exact=True)
            time.sleep(1.0)
        else:
            break
    dismiss_keyboard()
    # Already on the target chat?
    if find_role(name, max_y=0.15 * H):
        return True, "already-open"
    back_to_root()
    for e in els():
        r = e.get("role") or ""
        if r.startswith(name + ",") or r == name:
            tap_e(e, 1.2, hold=0.35)
            if find_role(name, max_y=0.15 * H) or find_role("发送"):
                return True, "session"
    s = find_role("搜索")
    if s:
        tap_e(s, 1.0)
    field = wait_for(lambda: find_role("AXElement", max_y=0.13 * H), 4)
    if not field:
        return False, "no search field"
    tap_e(field, 0.4)
    paste_text(name)
    if not els():
        tap_allow()
        time.sleep(0.8)
        field = find_role("AXElement", max_y=0.13 * H)
        if field:
            tap_e(field, 0.3)
            paste_text(name)
    res = wait_for(
        lambda: next(
            (
                x
                for x in els()
                if name in (x.get("role") or "")
                and x is not field
                and (x.get("center") or [0, 0])[1] > 0.13 * H
            ),
            None,
        ),
        8,
    )
    if not res:
        return False, "no search result"
    tap_e(res, 1.5)
    if not (find_role(name, max_y=0.15 * H) or find_role("发送")):
        return False, "chat did not open"
    return True, "search"


def dismiss_keyboard():
    # A focused keyboard hides the "+" button; tapping the message area
    # dismisses it without triggering any message action.
    if find_role("q", exact=True) or find_role("发送", exact=True):
        catscript.touch.down(int(W * 0.5), int(H * 0.42))
        time.sleep(0.08)
        catscript.touch.up()
        time.sleep(0.8)


def open_plus():
    # Already open?
    if find_role("文件", exact=True) and find_role("照片", exact=True):
        return True
    # With the keyboard up, the "+" lives at the right of the input bar
    # (around 55% of the screen height); without it, it is at the very
    # bottom.  Ignore the top-right "更多" (chat details).  The input bar
    # needs a slightly longer press than a normal button.
    e = find_role("更多", min_y=0.4 * H)
    if not e:
        return False
    tap_e(e, 0.9, hold=0.3)
    return True
