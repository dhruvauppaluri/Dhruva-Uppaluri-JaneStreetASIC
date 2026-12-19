import odb, re, collections, os
db = odb.dbDatabase.create(); odb.read_db(db, os.environ['ODB'])
blk = db.getChip().getBlock(); u = blk.getDbUnitsPerMicron()
def label(name):
    m = re.match(r'core\.g_lane\\?\[(\d)\\?\]', name)
    if m: return 'lane%s' % m.group(1)
    for p in ('core.mem','core.tape','host','core.'):
        if name.startswith(p): return {'core.':'core'}.get(p,p)
    if re.match(r'(_\d+_|net\d+|clknet|ANTENNA|split|rebuffer|hold|wire\d+|max_length)', name): return None
    return 'top'
nets = [n for n in blk.getNets() if n.getSigType() not in ('POWER','GROUND')]
nl = {n.getName(): label(n.getName()) for n in nets}
insts = list(blk.getInsts())
il = {}
for it in range(6):
    for i in insts:
        c = collections.Counter(nl[t.getNet().getName()] for t in i.getITerms() if t.getNet() and t.getNet().getName() in nl and nl[t.getNet().getName()])
        if c: il[i.getName()] = c.most_common(1)[0][0]
    for n in nets:
        if nl[n.getName()] is None:
            c = collections.Counter(il.get(t.getInst().getName()) for t in n.getITerms() if il.get(t.getInst().getName()))
            if c: nl[n.getName()] = c.most_common(1)[0][0]
# long nets: classify by set of instance labels at endpoints
pair = collections.Counter(); pairn = collections.Counter(); tot=0
for n in nets:
    xs=[];labs=set()
    for t in n.getITerms():
        ok,x,y = t.getAvgXY()
        if ok: xs.append(x)
        l = il.get(t.getInst().getName())
        if l: labs.add(l)
    for bt in n.getBTerms():
        for bp in bt.getBPins():
            b=bp.getBBox(); xs.append((b.xMin()+b.xMax())//2); labs.add('PIN')
    if len(xs)<2: continue
    w=(max(xs)-min(xs))/u
    if w>150:
        tot+=w
        k=' + '.join(sorted(labs)) if len(labs)<=3 else 'many(%d): %s' % (len(labs), ','.join(sorted(labs)))
        pair[k]+=w; pairn[k]+=1
print('long-net horizontal span total %.0f um' % tot)
for k,v in pair.most_common(30): print('%9.0f %5d  %s' % (v,pairn[k],k))
# where each block sits: x spread of its cells
pos=collections.defaultdict(list)
for i in insts:
    l=il.get(i.getName())
    if l and i.getMaster().getType()=='CORE':
        x,y=i.getLocation(); pos[l].append((x/u,y/u))
for l in sorted(pos):
    xs=sorted(p[0] for p in pos[l]); ys=sorted(p[1] for p in pos[l]); n=len(xs)
    print('%-10s cells %5d  x10-90%% %5.0f-%5.0f  y10-90%% %4.0f-%4.0f' % (l,n,xs[n//10],xs[9*n//10],ys[n//10],ys[9*n//10]))
