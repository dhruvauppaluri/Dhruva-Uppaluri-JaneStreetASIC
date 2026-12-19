# spans.py: horizontal span of every signal net, by span and by fanout (where
# the Metal3 demand comes from).  Run: ODB=<step>.odb openroad -python -exit spans.py

import odb, os, collections
db = odb.dbDatabase.create(); odb.read_db(db, os.environ['ODB'])
blk = db.getChip().getBlock(); u = blk.getDbUnitsPerMicron()
b = collections.Counter(); bn = collections.Counter(); fo = collections.Counter()
for n in blk.getNets():
    if n.getSigType() in ('POWER', 'GROUND'): continue
    xs = []
    for t in n.getITerms():
        ok, x, y = t.getAvgXY()
        if ok: xs.append(x)
    for bt in n.getBTerms():
        for bp in bt.getBPins():
            bb = bp.getBBox(); xs.append((bb.xMin()+bb.xMax())//2)
    if len(xs) < 2: continue
    w = (max(xs)-min(xs))/u
    k = '<25' if w < 25 else '<100' if w < 100 else '<300' if w < 300 else '<700' if w < 700 else '>=700'
    b[k] += w; bn[k] += 1
    f = len(xs)-1; fk = '1' if f == 1 else '2-4' if f <= 4 else '5-16' if f <= 16 else '>16'
    fo[fk] += w
tot = sum(b.values())
print('total x-span %.0f um' % tot)
for k in ['<25', '<100', '<300', '<700', '>=700']: print('  span %-6s %6d nets %9.0f um %5.1f%%' % (k, bn[k], b[k], 100*b[k]/tot))
for k in ['1', '2-4', '5-16', '>16']: print('  fanout %-5s %9.0f um %5.1f%%' % (k, fo[k], 100*fo[k]/tot))
