try:
    ok, how = open_chat()
    done(ok=ok, how=how, title=chat_title())
except Exception as e:
    done(ok=False, error=repr(e))
