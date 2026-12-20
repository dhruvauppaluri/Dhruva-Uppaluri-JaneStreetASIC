#!/bin/sh
# Equivalence of the routed netlist and the RTL (see README.md here).
#   PDK_LIB=/path/to/sg13cmos5l_stdcell_typ_1p20V_25C.lib ./run.sh
# The netlist is test/gate_level_netlist.v (gitignored: copy it from a GDS run's
# final/nl/*.nl.v and rename the module to tt_um_dhruvauppaluri_splice).
set -e
cd "$(dirname "$0")"
: "${PDK_LIB:?set PDK_LIB to the IHP SG13CMOS5L standard-cell liberty file}"
sed "s#@LIB@#$PDK_LIB#" equiv.ys.in > equiv.ys
yosys -q -l equiv.log equiv.ys || true
grep -E "are proven|Found a total" equiv.log | tail -2
