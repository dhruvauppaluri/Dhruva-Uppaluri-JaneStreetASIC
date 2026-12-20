"""Build docs/playground/index.html: one self-contained page that runs the
golden model in the browser (Pyodide).  The model, assembler, host driver,
decoders and example programs are embedded, so the page works from a file,
from any static host, or from GitHub Pages.

    python3 tools/playground/build.py
"""
import json
import os
import sys

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "test"))
sys.path.insert(0, os.path.dirname(__file__))

SETL = ["__init__.py", "isa.py", "asm.py", "model.py", "host.py", "simbus.py", "timing.py",
        "can.py"]


def main():
    import driver
    files = {f"setl/{f}": open(os.path.join(ROOT, "tools", "setl", f)).read() for f in SETL}
    files["protodec.py"] = open(os.path.join(ROOT, "test", "protodec.py")).read()
    files["driver.py"] = open(os.path.join(os.path.dirname(__file__), "driver.py")).read()
    examples = {}
    for name, ex in driver.EXAMPLES.items():
        src = open(os.path.join(ROOT, "programs", ex["file"])).read()
        examples[name] = dict(title=ex["title"], file=ex["file"], about=ex["about"], src=src,
                              data=ex["data"], ta=ex["ta"], tb=ex["tb"], cycles=ex["cycles"],
                              pins=ex["pins"])
    tpl = open(os.path.join(os.path.dirname(__file__), "template.html")).read()
    page = (tpl.replace("/*FILES*/{}", json.dumps(files))
               .replace("/*EXAMPLES*/{}", json.dumps(examples)))
    out = os.path.join(ROOT, "docs", "playground", "index.html")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    open(out, "w").write(page)
    print(f"wrote {out}: {len(page) // 1024} KB, {len(examples)} examples")


if __name__ == "__main__":
    main()
