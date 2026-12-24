"""Remove the absolute build path from the bundled Frida agent's source map.

frida-compile writes ``sourceRoot`` as the absolute path of the build machine
(e.g. ``/Users/you/.../wxcli/agents/``).  That leaks a local username into the
published bundle and is useless to anyone else, so the build rewrites it.
"""

from pathlib import Path

here = Path(__file__).resolve().parent
target = here.parent / "wxagent.js"
prefix = str(here) + "/"

text = target.read_text(encoding="utf-8")
target.write_text(text.replace(prefix, ""), encoding="utf-8")
print("stripped", prefix, "from", target.name)
