"""SETL record format: the single source of truth for field positions.

Every SRAM word is one 64-bit *state record*.  A lane holds one record at a
time.  On the first tick in a state it performs the record's entry action;
on every tick it evaluates WAIT and, when WAIT holds, moves to T1 if BR holds
else T0.  See docs/ARCHITECTURE.md for the full semantics.
"""

# (name, msb, lsb)
FIELDS = [
    ("t1",     63, 55),  # next state when BR is true
    ("t0",     54, 46),  # next state when BR is false
    ("w_inv",  45, 45),
    ("w_sel",  44, 41),  # WAIT condition
    ("b_inv",  40, 40),
    ("b_sel",  39, 36),  # BR condition
    ("isel",   35, 31),  # input select (pin conditions + shift-in bit)
    ("omask",  30, 27),  # which output slots the entry action sets
    ("oval",   26, 23),  # values for those slots
    ("sout_en", 22, 22),  # slot SOUT_SLOT <= shift-register out bit
    ("sout",   21, 20),
    ("sh",     19, 19),  # shift the shift register (in-bit = in_vec[isel])
    ("fifo",   18, 17),  # 0 none, 1 pop TX->SR, 2 push SR->RX, 3 SR<=IMM[7:0]
    ("cnt",    16, 15),  # 0 none, 1 dec, 2 load IMM[7:0], 3 inc
    ("tmr",    14, 13),  # 0 none, 1 load TA, 2 load TB, 3 load IMM
    ("flag",   12, 11),  # 0 none, 1 set flag, 2 clear flag, 3 raise host event
    ("xop",    10,  9),  # 0 none, 1 stopwatch clear, 2 TA<=SW, 3 TB<=SW*1.5
    ("imm",     8,  0),
]
FIELD = {n: (m, l) for n, m, l in FIELDS}

FIFO_NONE, FIFO_POP, FIFO_PUSH, FIFO_LDI = range(4)
CNT_NONE, CNT_DEC, CNT_LDI, CNT_INC = range(4)
TMR_NONE, TMR_TA, TMR_TB, TMR_IMM = range(4)
FLAG_NONE, FLAG_SET, FLAG_CLR, FLAG_EVENT = range(4)
XOP_NONE, XOP_SWCLR, XOP_TASW, XOP_TBSW = range(4)

# Condition selectors (4 bits) -- an inversion bit sits beside each.
COND = {
    "always": 0,
    "timer": 1,     # timer == 0 (after this tick's action)
    "cnt0": 2,      # counter == 0
    "txready": 3,   # TX FIFO holds a byte
    "rxfull": 4,    # RX FIFO is full
    "pin": 5,       # in_vec[isel] is high
    "rise": 6,      # rising edge of in_vec[isel] since the previous tick in this state
    "fall": 7,
    "edge": 8,
    "edge_or_timer": 9,
    "match": 10,    # ((SR ^ MATCH) & MASK) == 0
    "bit": 11,      # shift register out-end bit
    "hflag": 12,    # host flag for this lane
    "crcok": 13,    # CRC register == residue (after this tick's update)
    "ones": 14,     # ones-run counter reached the run length (bit stuffing)
    "never": 15,    # reserved, reads as 0
}

# Input vector (32 entries) used by ISEL
PINS = {}
for i in range(8):
    PINS[f"ui{i}"] = i
    PINS[f"uio{i}"] = 8 + i
for i in range(7):
    PINS[f"uo{i}"] = 16 + i
for i in range(4):
    PINS[f"flag{i}"] = 24 + i     # flags of the four lanes of the lane's own core
PINS["partner"] = 23              # flag of the partner lane in the other core (lane g ^ 4)
PINS["brdy"] = 28                 # bit engine: TX holding register empty / RX byte ready
PINS["bend"] = 29                 # bit engine: TX drained (line idle) / RX end of frame
PINS["zero"] = 30
PINS["one"] = 31

NWORDS = 512        # records (shared by all lanes)
NLANES = 4          # lanes per register page (page 0: lanes 0-3, page 1: lanes 4-7)
NLANES_ALL = 8
NFULL = 2           # lanes 0-1 have bit engines (and 32-bit CRCs, deeper FIFOs)
TAPE_BYTES = 2048   # tape (data memory)


def pack(**kw) -> int:
    w = 0
    for name, val in kw.items():
        msb, lsb = FIELD[name]
        width = msb - lsb + 1
        if not 0 <= val < (1 << width):
            raise ValueError(f"field {name}={val} does not fit {width} bits")
        w |= val << lsb
    return w


def unpack(w: int) -> dict:
    return {n: (w >> l) & ((1 << (m - l + 1)) - 1) for n, m, l in FIELDS}


# Host register map ---------------------------------------------------------
LANE_STRIDE = 0x10
R_CTRL, R_START_LO, R_START_HI, R_DIV = 0, 1, 2, 3
# CTRL: [0] MSB-first shift, [1] CRC enable, [2] CRC/run bit = input bit (else out bit),
#       [3] CRC shifts left (MSB-first polynomial), [6:4] run length (0 = off),
#       [7] run counts identical bits of either polarity (CAN) instead of 1s (USB)
CTRL_MSB, CTRL_CRC, CTRL_CRC_IN, CTRL_CRC_LEFT, CTRL_RUN_ANY = 0x01, 0x02, 0x04, 0x08, 0x80
R_TA_LO, R_TA_HI, R_TB_LO, R_TB_HI = 4, 5, 6, 7
R_OMAP0 = 8          # 8..11
R_OUTINIT = 0xC   # writing it to a stopped lane also sets the slots immediately
R_MATCH, R_MASK, R_FIFO = 0xD, 0xE, 0xF

G_CTRL = 0x80        # [0] 4-lane mode, [1] 8-lane mode
G_RUN = 0x81         # [3:0] run bits, 0->1 restarts a lane at START
G_ID = 0x82
G_VERSION = 0x83
G_EVENTS = 0x84      # [3:0] events, [7:4] flags
G_HFLAG = 0x85
G_HOSTERR = 0x86     # sticky, write 1s to clear: [0] host memory request lost
                     # (lanes kept the memory busy), [1] host read data late,
                     # [2] (live) a host memory request is still waiting
G_STATUS = 0x88      # +lane: [2:0] tx level, [5:3] rx level (both saturate at 7), [6] event,
                     # [7] overflow; write 1s to clear 6/7.  Full levels: G_LEVEL
G_PC = 0x8C          # +lane: pc[7:0]
G_SR = 0x90          # +lane
G_CNT = 0x94         # +lane
G_PCHI = 0x98        # [3:0] pc[8] per lane
G_LEVEL = 0xC0       # +2*lane: [4:0] TX level, [6] event, [7] overflow; +1: [4:0] RX level
FIFO_DEPTH = 16      # RX FIFO depth of lanes 0-1 (lanes 2-7: 4)
TX_DEPTH = 8         # TX FIFO depth of lanes 0-1 (lanes 2-7: 4)
G_CRC = 0xA0         # +8*lane: POLY lo/hi, INIT lo/hi, RES lo/hi, CRC lo/hi (CRC is read/write)

# `ld` with IMM[8] set is a special form (the SR load from IMM[7:0] is replaced):
LD_CRC_LO, LD_CRC_HI, LD_CRC_CLR, LD_ONES_CLR = 0x100, 0x101, 0x102, 0x103
# inverted CRC bytes for protocols that send the complement (USB, HDLC/PPP); they
# also freeze the CRC register until the next `crc clr`, so sending it is harmless
LD_CRC_NLO, LD_CRC_NHI = 0x104, 0x105

# SETL 2 extended special ops (still `ld` with IMM[8] set; IMM[7:0] selects the op)
LD_CRC_B2, LD_CRC_B3 = 0x106, 0x107          # SR <= CRC[23:16] | CRC[31:24]
LD_CRC_NB2, LD_CRC_NB3 = 0x10E, 0x10F        # complemented, and freeze the CRC
LD_TAPE_RD = 0x110    # SR <= tape[PTR] at the lane's next tick; PTR++
LD_TAPE_WR = 0x111    # tape[PTR] <= SR (after this tick's shift); PTR++
LD_PTR_SR = 0x112     # PTR <= {PBASE, SR}
LD_PTR_CLR = 0x113    # PTR <= {PBASE, 0}
LD_TAPE_LUT = 0x114   # SR <= tape[{LBASE, SR}] at the lane's next tick (PTR unchanged)
LD_CNT_SR = 0x115     # CNT <= SR (data-dependent lengths)
LD_SR_CNT = 0x116     # SR <= CNT
LD_SER = 0x120        # bit engine TX holding register <= SR (CRC on)
LD_SER_RAW = 0x121    # ... byte bypasses the CRC
LD_SER_CLR = 0x122    # ... raw byte, and the CRC restarts from INIT at its start (PID, SFD)
LD_SER_CRC = 0x123    # ... send the next CRC byte (taken when the byte starts)
LD_SER_POP = 0x124    # holding register <= TX FIFO head (pop), CRC on
LD_SER_POPRAW = 0x125
LD_SER_POPCLR = 0x126
LD_DES = 0x128        # SR <= RX byte (bit engine), clears BRDY
LD_DES_PUSH = 0x129   # RX FIFO <= RX byte
LD_DES_TAPE = 0x12A   # tape[PTR] <= RX byte; PTR++
LD_BE_ON, LD_BE_OFF = 0x130, 0x131
LD_STUFF_ON, LD_STUFF_OFF = 0x132, 0x133
LD_BE_RX, LD_BE_TX = 0x134, 0x135

# Host command byte: [7:6] op, [5] no auto-increment, [1:0] page
PAGE_A, PAGE_B, PAGE_X = 0, 1, 2        # registers: lanes 0-3, lanes 4-7, extended
MPAGE_REC, MPAGE_TAPE = 0, 2            # memory: records, tape

# Extended page (PAGE_X): lane g (0-7) at 0x10*g
X_BE_CTRL = 0x0    # [0] EN [1] RX [3:2] code (0 NRZ, 1 NRZI, 2 Manchester) [4] STUFF
                   # [5] DIFF (slot1 = ~slot0) [6] SE0 (TX EOP / RX EOP detect) [7] HUNT (RX sync)
X_BE_CTRL2 = 0x1   # [1:0] clock: 0 NCO, 1 ext rising, 2 ext falling; [2] CLKOUT on slot1
                   # [3] IDLE line level; [4] CRC bytes complemented
X_BE_PER_LO, X_BE_PER_HI = 0x2, 0x3   # bit period - 1, in clocks
X_BE_ISEL = 0x4    # RX data input (in_vec index); SE0 also reads ISEL+1
X_BE_CSEL = 0x5    # external clock input
X_BE_SYNC, X_BE_SMASK = 0x6, 0x7
X_BE_CRCSKIP = 0x8  # RX: bytes after sync before the CRC window opens
X_BE_IDLE = 0x9    # RX: end of frame after IDLE*16 clocks without an edge (0 = off)
X_LINK = 0xA       # [3] enable [2:0] source lane: its RX FIFO feeds this lane's TX FIFO
X_TAPE = 0xB       # [2:0] PBASE (pointer page) [6:4] LBASE (lookup table page)
X_PTR_LO, X_PTR_HI = 0xC, 0xD
X_CRCW = 0xE       # [4:0] CRC width - 1 (reset 15)
X_BE_STAT = 0xF    # [0] BRDY [1] BEND [2] synced [3] overrun/drop [4] stuff error; write 1s clear [4:3]
BE_EN, BE_RX, BE_STUFF, BE_DIFF, BE_SE0, BE_HUNT = 0x01, 0x02, 0x10, 0x20, 0x40, 0x80
BE_NRZ, BE_NRZI, BE_MANCH = 0x00, 0x04, 0x08
BE2_EXT_RISE, BE2_EXT_FALL, BE2_CLKOUT, BE2_IDLE1, BE2_CRCINV = 0x01, 0x02, 0x04, 0x08, 0x10
X_CRCHI = 0x80     # +8*g: POLY[31:16], INIT[31:16], RES[31:16], CRC[31:16] (little-endian)
X_RUNALL = 0xC0    # [7:0] run bits of all eight lanes, written in the same clock
X_ID2 = 0xC1
X_EVENTS = 0xC2    # [7:0] events of all lanes (read)
X_FLAGS = 0xC3     # [7:0] flags of all lanes (read)
X_MODE = 0xC4      # [0] 4-lane mode, [1] 8-lane mode (also G_CTRL[1:0] on page 0)

CHIP_ID = 0x5E
CHIP_VERSION = 0x02
CHIP_ID2 = 0x52

# OMAP byte: [4:0] pin (0-6 uo0-6, 8-15 uio0-7, else unmapped), [5] open-drain, [6] invert,
# [7] tri-state (uio pins only): the slot drives the data, the lane's next slot
# (k+1 mod 4, uninverted) is the output enable -- e.g. SPI MISO released while CS is high
OMAP_NONE = 0x1F
OMAP_OD = 0x20
OMAP_INV = 0x40
OMAP_OE = 0x80


def omap_pin(name: str) -> int:
    if name.startswith("uio"):
        return 8 + int(name[3:])
    if name.startswith("uo"):
        n = int(name[2:])
        if n > 6:
            raise ValueError("uo7 is the host MISO pin")
        return n
    raise ValueError(f"not an output pin: {name}")
