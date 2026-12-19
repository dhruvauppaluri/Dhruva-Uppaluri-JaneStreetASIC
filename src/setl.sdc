# SETL timing constraints: LibreLane's default constraints, plus one exception.
source $::env(FALLBACK_SDC)

# setl_cfg.v: the configuration registers are latches opened by an integrated
# clock gate for the high phase of the clock after a host write.  Their data
# input (the host's write-data register) is held for many clocks before and
# after the write strobe (setl_host.v), so the D pins are not a timing path;
# without this, a transparent latch reports zero slack (time borrowing) and the
# resizer counts all of them as violations.  The clock-gate enables and the
# latch outputs are still timed normally.
set setl_cfg_d {}
foreach setl_l [get_cells -hierarchical -filter "ref_name == sg13cmos5l_dlhrq_1"] {
    lappend setl_cfg_d [get_pins -of_objects $setl_l -filter "direction == input"]
}
set setl_cfg_dpins {}
foreach setl_pl $setl_cfg_d {
    foreach setl_p $setl_pl {
        if {[string match */D [get_full_name $setl_p]]} { lappend setl_cfg_dpins $setl_p }
    }
}
puts "\[INFO] setl.sdc: [llength $setl_cfg_dpins] configuration latch inputs are false paths"
if {[llength $setl_cfg_dpins] > 0} { set_false_path -to $setl_cfg_dpins }

# Clock uncertainty for hold.  The default constraints apply
# CLOCK_UNCERTAINTY_CONSTRAINT (0.25 ns) to setup and hold alike, but most of
# that is clock jitter, which cannot affect a hold check (launch and capture
# are the same clock edge).  Clock-tree variation is already covered by the
# +/-5 % timing derate, and the resizer still adds its 0.1 ns hold margin at
# every corner.  With 0.25 ns the flow added ~4,700 hold buffers (~70k um^2),
# which this tile cannot route.  Setup keeps the full 0.25 ns.
set_clock_uncertainty -hold 0.05 [all_clocks]
