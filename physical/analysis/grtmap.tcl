read_db $::env(ODB)
set_routing_layers -signal Metal2-Metal4
set_global_routing_layer_adjustment Metal2-Metal4 $::env(ADJ)
global_route -verbose -congestion_iterations $::env(ITERS) -allow_congestion -congestion_report_file $::env(RPT)
exit
