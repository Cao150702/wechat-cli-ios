try:
    data = [e for e in els()]
    try:
        catscript.screen.snapshot(P.get("screenshot") or "/tmp/wxcli_tree.png")
    except Exception:
        pass
    done(ok=True, front=catscript.app.front(), count=len(data), elements=data[:200])
except Exception as e:
    done(ok=False, error=repr(e))
