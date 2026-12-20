"""Reproduce a blind-trial draw: python3 docs/blind/draw.py [round-of-the-trial]
Reads that trial's pool, drand round and count from docs/blind/README.md
(trial 1: the first section; trial 2: the "# Round 2" section), fetches the
drand round (https://api.drand.sh/public/<round>) and prints the protocols."""
import hashlib
import json
import os
import re
import sys
import urllib.request

trial = int(sys.argv[1]) if len(sys.argv) > 1 else 1
doc = open(os.path.join(os.path.dirname(__file__), "README.md")).read()
doc = doc.split("\n# Round 2\n")[trial - 1]
pool = re.findall(r"^\s*\d+ (\w+)$", doc.split("```")[1], re.M)
rnd_no = int(re.search(r"\*\*round (\d+)\*\*", doc).group(1))
count = int(re.search(r"the first \*\*(\d+)\*\* distinct", doc).group(1))
url = f"https://api.drand.sh/public/{rnd_no}"
try:
    beacon = json.load(urllib.request.urlopen(url))
except Exception:                       # e.g. a Python without root certificates
    import subprocess
    beacon = json.loads(subprocess.run(["curl", "-s", url], capture_output=True, text=True).stdout)
rnd = beacon["randomness"]
picked, k = [], 0
while len(picked) < count:
    i = int(hashlib.sha256(f"{rnd}:{k}".encode()).hexdigest(), 16) % len(pool)
    if pool[i] not in picked:
        picked.append(pool[i])
    k += 1
print(f"round {rnd_no} randomness {rnd}")
print("pool of", len(pool))
for p in picked:
    print(p)
