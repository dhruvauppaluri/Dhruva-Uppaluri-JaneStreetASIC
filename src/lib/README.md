# Standard-cell timing libraries (patched copies)

Copies of the IHP SG13CMOS5L standard-cell liberty files
(`libs.ref/sg13cmos5l_stdcell/lib/`, IHP-Open-PDK, Apache-2.0) for the three
sign-off corners, with one line changed:

    default_max_fanout : 8;   ->   default_max_fanout : 32;

`src/config.json` points `CELL_LIBS` here. A fan-out limit is a design rule,
not characterization data: the resizer still enforces every cell's
`max_capacitance` and `max_transition` from the same files, and timing uses the
same tables. With the PDK's limit of 8 the resizer inserted ~4,150 buffers
for fan-out alone (it ignores `set_max_fanout` in the SDC), which this tile
cannot route; with 32 it inserts ~2,800, and first-pass global-route overflow
drops by about 35 %. Regenerate with:

    sed 's/default_max_fanout : 8;/default_max_fanout : 32;/' <pdk lib> > <here>
