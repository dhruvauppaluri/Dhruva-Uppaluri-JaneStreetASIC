read_db $::env(ODB)
foreach n {VPWR VGND} {
  if {[catch {check_power_grid -net $n} r]} { puts "RESULT $n FAIL: $r" } else { puts "RESULT $n OK: $r" }
}
exit
