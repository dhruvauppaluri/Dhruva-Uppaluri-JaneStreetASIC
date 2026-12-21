"""Pin traces for the demo video, from the golden model (the RTL matches it on every clock)."""
import json, sys, os
S = sys.argv[1]
sys.path[:0] = [S + "/setl/test", S + "/setl/tools", S + "/setl/tools/playground"]
os.chdir(S + "/setl/test")
import protobench as pb
from protocols import TESTS
made = []
orig = pb.Bench.__init__
def init(self):
    orig(self); made.append(self)
pb.Bench.__init__ = init
pb.run_model(TESTS["eight_at_once"])
b = made[-1]
pins = ["uo0", "ui0", "uo1", "uo2", "uo3", "uo4", "uo5", "uo6", "uio1", "uio2"]
t0 = b.la.rec[0][0]
json.dump({"cycles": b.cycle, "edges": {p: b.la.edges(p, 0) for p in pins}},
          open(S + "/video/eight.json", "w"))
print("eight", b.cycle)
import driver
ex = driver.EXAMPLES["uart"]
src = open(S + "/setl/programs/" + ex["file"]).read()
r = driver.run("uart", src, ex["data"], ex["ta"], ex["tb"])
r["src"] = src
json.dump(r, open(S + "/video/uart.json", "w"))
print("uart keys", list(r.keys()) if r else None)
