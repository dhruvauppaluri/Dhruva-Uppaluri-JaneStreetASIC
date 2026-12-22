# NEGATIVE RESULT, kept for reference (docs/PHYSICAL.md): fencing each lane into a
# power-domain region made the lanes compact but raised first-pass overflow.

# regplace.py: replay global + detailed placement on a pre-placement odb, optionally
# with each lane fenced into a region; then a first-pass global route and lane spreads.
# env: ODB (step-28 odb), LIBS (space-separated liberty files), LAYOUT (none|cols|...),
#      OUT (prefix for reports)
import os, re, json, collections
from openroad import Tech, Design
tech = Tech()
for lib in os.environ['LIBS'].split(): tech.readLiberty(lib)
design = Design(tech); design.readDb(os.environ['ODB'])
blk = design.getBlock(); u = blk.getDbUnitsPerMicron()
import odb
lay = json.loads(os.environ.get('LAYOUT', '{}'))     # {"0": [x0,y0,x1,y1], ...}
if lay == 'auto':
    # lane columns in the band above the macros, sized for density RD, with a
    # gap of width GAPW centred at GAPX for the core logic
    area = collections.Counter()
    pat0 = re.compile(r'^core\.g_lane\\?\[(\d)\\?\]\.')
    for i in blk.getInsts():
        m = pat0.match(i.getName())
        if m: area[m.group(1)] += i.getMaster().getWidth() * i.getMaster().getHeight() / u / u
    y0, y1 = float(os.environ.get('BANDY0', '200')), 706.86
    d = float(os.environ.get('RD', '0.62'))
    w = {k: area[k] / (d * (y1 - y0)) for k in area}
    gx, gw = float(os.environ.get('GAPX', '1025')), float(os.environ.get('GAPW', '150'))
    left = sum(w[k] for k in '0123'); x = gx - gw / 2 - left
    lay = {}
    for k in '01234567':
        if k == '4': x = gx + gw / 2
        lay[k] = [round(x, 2), y0, round(x + w[k], 2), y1]; x += w[k]
    print('lane areas', {k: round(v) for k, v in sorted(area.items())})
    print('layout', lay)
pat = re.compile(r'^core\.g_lane\\?\[(\d)\\?\]\.')
cnt = collections.Counter()
regions = {}
for k, r in lay.items():
    reg = odb.dbRegion.create(blk, 'lane%s' % k)
    odb.dbBox.create(reg, int(r[0]*u), int(r[1]*u), int(r[2]*u), int(r[3]*u))
    g = odb.dbGroup.create(reg, 'lane%s' % k)
    g.setType(os.environ.get('GTYPE', 'POWER_DOMAIN'))
    regions[k] = g
for i in blk.getInsts():
    m = pat.match(i.getName())
    if m:
        cnt[m.group(1)] += 1
        if m.group(1) in regions and i.getMaster().getType() == 'CORE':
            regions[m.group(1)].addInst(i)
print('lane cells by name', dict(sorted(cnt.items())), 'total insts', len(list(blk.getInsts())))
ev = design.evalTclString
ev('set_routing_layers -signal Metal2-Metal4 -clock Metal2-Metal4')
ev('global_placement -density %s -routability_driven -pad_right 0 -pad_left 0 -init_wirelength_coef 0.25' % os.environ.get('DENS', '0.68'))
ev('detailed_placement -max_displacement {500 100}')
ev('set_global_routing_layer_adjustment Metal2-Metal4 0.3')
ev('global_route -verbose -congestion_iterations 0 -allow_congestion -congestion_report_file %s.rpt' % os.environ['OUT'])
pos = collections.defaultdict(list)
for i in blk.getInsts():
    m = pat.match(i.getName())
    if m and i.getMaster().getType() == 'CORE':
        x, y = i.getLocation(); pos[m.group(1)].append(x/u)
for k in sorted(pos):
    xs = sorted(pos[k]); n = len(xs)
    print('lane%s cells %5d x10-90%% %5.0f-%5.0f' % (k, n, xs[n//10], xs[9*n//10]))
odb.write_db(design.getDb(), os.environ['OUT'] + '.odb') if hasattr(odb, 'write_db') else None
