try:
    ok, how = open_chat()
    if not ok:
        done(ok=False, error="open chat failed: " + str(how))
    if not open_plus():
        done(ok=False, error="plus button not found")
    if not tap_role("文件", exact=True):
        done(ok=False, error="file entry not found")
    time.sleep(1.0)
    if not tap_role("手机文件", exact=True):
        done(ok=False, error="phone files tab not found")
    time.sleep(0.8)
    if not tap_role("选取", exact=True):
        done(ok=False, error="choose button not found")
    time.sleep(2.2)
    if find_role("浏览"):
        tap_role("浏览", exact=True)
        time.sleep(0.8)
    # The browse root lists locations such as iCloud Drive, 我的 iPhone,
    # 下载...  Enter "On My iPhone" before looking for the app folder.
    if find_role("我的iPhone", exact=True):
        tap_role("我的iPhone", exact=True)
        time.sleep(1.2)
    folder = P.get("folder")
    if folder:
        e = wait_for(lambda: find_role(folder, startswith=True), 6)
        if not e:
            done(ok=False, error="folder not found: " + folder, roles=roles()[:30])
        tap_e(e, 1.2)
    filename = P.get("filename")
    # The Files picker hides the extension and appends metadata, e.g.
    # "wxcli_small, 文本文件, 01:11, 33 字节".
    stem = filename.rsplit(".", 1)[0] if filename else ""
    f = wait_for(lambda: find_role(stem), 6)
    if not f:
        done(ok=False, error="file not found: " + str(filename), roles=roles()[:30])
    tap_e(f, 0.8)
    if not tap_role("打开", exact=True):
        done(ok=False, error="open button not found")
    time.sleep(1.8)
    if not tap_role("发送", exact=True):
        done(ok=False, error="send button not found after picking file")
    time.sleep(2.0)
    done(ok=True, chat=chat_title(), file=filename)
except Exception as e:
    done(ok=False, error=repr(e))
