# Makefile
# See https://docs.cocotb.org/en/stable/quickstart.html for more info

# defaults
SIM ?= icarus
FST ?= -fst # Use more efficient FST format
TOPLEVEL_LANG ?= verilog
SRC_DIR = $(PWD)/../src
PROJECT_SOURCES = project.v setl_core.v setl_lane.v setl_fifo.v setl_cfg.v setl_host.v setl_mem.v setl_tape.v

ifneq ($(GATES),yes)

# RTL simulation:
SIM_BUILD				= sim_build/rtl$(SETL_MEM)
# SETL_MEM=small simulates the 64-word fallback memory (what the stock-flow GDS contains)
# SETL_MEM=ihp     simulates the IHP SRAM macro models (512x64 records, 512x32 tape)
ifeq ($(SETL_MEM),ihp)
COMPILE_ARGS    += -DSETL_IHP_SRAM -DFUNCTIONAL
VERILOG_SOURCES += $(PWD)/ihp_sram/RM_IHPSG13_1P_512x32_c2_bm_bist.v $(PWD)/ihp_sram/RM_IHPSG13_1P_512x64_c2_bm_bist.v $(PWD)/ihp_sram/RM_IHPSG13_1P_core_behavioral_bm_bist.v
else ifneq ($(SETL_MEM),small)
COMPILE_ARGS    += -DSETL_SIM_BACKDOOR -DSETL_SIM_FULLMEM
endif
VERILOG_SOURCES += $(addprefix $(SRC_DIR)/,$(PROJECT_SOURCES))

else

# Gate level simulation:
SIM_BUILD				= sim_build/gl
COMPILE_ARGS    += -DGL_TEST
COMPILE_ARGS    += -DFUNCTIONAL
COMPILE_ARGS    += -DSIM
# Cell models for the PDK in $(PDK) (ihp-sg13cmos5l or ihp-sg13g2), e.g. sg13cmos5l_stdcell.v
PDK ?= ihp-sg13cmos5l
PDK_CELL_PREFIX = $(patsubst ihp-%,%,$(PDK))
PDK_LIBS_REF = $(PDK_ROOT)/$(PDK)/libs.ref
VERILOG_SOURCES += $(PDK_LIBS_REF)/$(PDK_CELL_PREFIX)_io/verilog/$(PDK_CELL_PREFIX)_io.v
# Newer PDK versions ship the UDP (user-defined primitive) models in a separate file
VERILOG_SOURCES += $(wildcard $(PDK_LIBS_REF)/$(PDK_CELL_PREFIX)_stdcell/verilog/$(PDK_CELL_PREFIX)_udp.v)
VERILOG_SOURCES += $(PDK_LIBS_REF)/$(PDK_CELL_PREFIX)_stdcell/verilog/$(PDK_CELL_PREFIX)_stdcell.v

# IHP SRAM macro models (only used if the netlist contains the macros)
VERILOG_SOURCES += $(PWD)/ihp_sram/RM_IHPSG13_1P_512x32_c2_bm_bist.v $(PWD)/ihp_sram/RM_IHPSG13_1P_512x64_c2_bm_bist.v $(PWD)/ihp_sram/RM_IHPSG13_1P_core_behavioral_bm_bist.v

# this gets copied in by the GDS action workflow
VERILOG_SOURCES += $(PWD)/gate_level_netlist.v

endif

# Allow sharing configuration between design and testbench via `include`:
COMPILE_ARGS 		+= -I$(SRC_DIR)

# Include the testbench sources:
VERILOG_SOURCES += $(PWD)/tb.v
TOPLEVEL = tb

# List test modules to run, separated by commas and without the .py suffix:
ifneq ($(GATES),yes)
COCOTB_TEST_MODULES ?= test,test_setl2,test_random,test_protocols
else
COCOTB_TEST_MODULES ?= test,test_setl2,test_random
endif
export SETL_MEM
export BLIND
export PYTHONPATH := $(PWD)/../tools:$(PWD):$(PYTHONPATH)

# include cocotb's make rules to take care of the simulator setup
include $(shell cocotb-config --makefiles)/Makefile.sim
