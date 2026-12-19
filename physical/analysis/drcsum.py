# drcsum.py <file.drc>: summarize an OpenROAD detailed-routing DRC report by
# type/layer, by the nets involved (power or signal) and by 100 um location.
import re, sys, collections
txt = open(sys.argv[1]).read()
viol = re.findall(r"violation type: ([^\n]+)\n\s*srcs:([^\n]*)\n.*?bbox = \( *([-\d.]+), *([-\d.]+) *\) - \( *([-\d.]+), *([-\d.]+) *\) on Layer (\S+)", txt, re.S)
print(len(viol), 'violations')
kind = collections.Counter(); who = collections.Counter(); where = collections.Counter(); ex = {}
for t, srcs, x0, y0, x1, y1, layer in viol:
    s = srcs.split()
    pw = any(re.search(r'(^|/)(VPWR|VGND)$|net:VPWR|net:VGND', x) for x in s)
    kind[(t.strip(), layer)] += 1
    k = ('power+' if pw else 'signal-only') + ' ' + t.strip() + ' ' + layer
    who[k] += 1; ex.setdefault(k, srcs.strip()[:160])
    where[(int(float(x0)) // 100 * 100, int(float(y0)) // 100 * 100)] += 1
for k, v in kind.most_common(): print('%6d  %s on %s' % (v, k[0], k[1]))
print('-- by nets involved')
for k, v in who.most_common(12): print('%6d  %s   e.g. %s' % (v, k, ex[k]))
print('-- by location (x, y of 100 um cell)')
for k, v in where.most_common(15): print('%6d  %s' % (v, k))
