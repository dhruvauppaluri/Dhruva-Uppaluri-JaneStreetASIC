"""Reproduce the blind trial's draw: python3 docs/blind/draw.py
Reads the pool and the round from docs/blind/README.md, fetches that round
from drand (https://api.drand.sh/public/<round>) and prints the 6 protocols."""
import hashlib
import json
import os
import re
import urllib.request

doc = open(os.path.join(os.path.dirname(__file__), "README.md")).read()
pool = re.findall(r"^\s*\d+ (\w+)$", doc.split("```")[1], re.M)
rnd_no = int(re.search(r"round (\d+)", doc).group(1))
url = f"https://api.drand.sh/public/{rnd_no}"
try:
    beacon = json.load(urllib.request.urlopen(url))
except Exception:                       # e.g. a Python without root certificates
    import subprocess
    beacon = json.loads(subprocess.run(["curl", "-s", url], capture_output=True, text=True).stdout)
rnd = beacon["randomness"]
picked, k = [], 0
while len(picked) < 6:
    i = int(hashlib.sha256(f"{rnd}:{k}".encode()).hexdigest(), 16) % len(pool)
    if pool[i] not in picked:
        picked.append(pool[i])
    k += 1
print(f"round {rnd_no} randomness {rnd}")
print("pool of", len(pool))
for p in picked:
    print(p)
