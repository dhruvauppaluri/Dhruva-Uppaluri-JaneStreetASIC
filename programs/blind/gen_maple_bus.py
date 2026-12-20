"""Generates maple_bus.setl: a SEGA Maple bus (Dreamcast) host and device.

    python3 programs/blind/gen_maple_bus.py > programs/blind/maple_bus.setl

Two programs, MSB first, slot 0 = SDCKA, slot 1 = SDCKB (open-drain, both
lanes on the same two uio pins: the router ORs the open-drain enables, so the
lanes and any outside driver form a wired-AND bus).

maple_host (lane 0): the Dreamcast side.  Sends the frames on its tape page,
each [N][N bytes] (N = 4 header bytes + 4 per data word), until N = 0, then
raises a host event.  TB+1 ticks of idle follow each frame (time for the
device to answer).

maple_dev (lane 1): a controller.  Receives a frame into a tape buffer, checks
its XOR checksum and that the destination is the main device of a port
(dst & 0x3F = 0x20, the lane's MATCH/MASK), then looks the command up in its
LUT page, which gives the offset of the canned answer on its pointer page
([N][bytes], N = 0: stay silent), and sends it TB+1 ticks after the bus went
idle.

Wire format (what sigrok's maple_bus decodes):
  idle: both lines high.
  start: SDCKA low, SDCKB pulses low 4 times, SDCKA high.
  bits, MSB first, alternating:  phase A: SDCKB carries the bit and a falling
    SDCKA clocks it;  phase B: SDCKA carries the bit and a falling SDCKB clocks it.
  end: SDCKB low, SDCKA pulses low twice, both lines high.
  frame: size, source, destination, command, 4*size data bytes, XOR checksum.

The transmitters split every bit into "setup" (the clock line goes high and
the data line takes the bit: nothing ever falls) and "clock" (the clock line
falls), TA+1 ticks each.  The checksum is the lane CRC as an 8-bit MSB-first
CRC with polynomial 0x01 (x^8 + 1): rotate and XOR in, a running XOR of the
bytes, sent with `crc lo`.
"""

BUF = 0xC0          # device receive buffer on its pointer page


def tx(p, flag, go, e4):
    """One frame transmitter; PTR at the frame's N byte; ends at e4."""
    s = []
    s.append(f"{p}_frame:  tape rd                                   ; SR <- N")
    s.append(f"{p}_n:      cnt sr                                    if cnt0 goto {go[0]} else {p}_go")
    s.append(f"{p}_go:     crc clr flag clr {go[1]}")
    s.append(f"{p}_s0:     set 0=0 timer=TA wait timer               ; start: SDCKA low")
    for k in range(4):
        s.append(f"{p}_s{2 * k + 1}:     set 1=0 timer=TA wait timer")
        s.append(f"{p}_s{2 * k + 2}:     set 1=1 timer=TA wait timer")
    s.append(f"{p}_s9:     set 0=1 timer=TA wait timer               ; SDCKA high after 4 SDCKB pulses")
    s.append(f"{p}_byte:   tape rd                                   ; SR <- next byte")
    for bit in range(7, -1, -1):
        if bit % 2:   # phase A: data on SDCKB (slot 1), SDCKA clocks
            s.append(f"{p}_b{bit}a:    set 0=1 out 1 shift timer=TA wait timer")
            s.append(f"{p}_b{bit}c:    set 0=0 timer=TA wait timer")
        else:         # phase B: data on SDCKA (slot 0), SDCKB clocks
            s.append(f"{p}_b{bit}a:    set 1=1 out 0 shift timer=TA wait timer")
            if bit:
                s.append(f"{p}_b{bit}c:    set 1=0 timer=TA wait timer")
            else:
                s.append(f"{p}_b0c:    set 1=0 dec in {flag} timer=TA wait timer"
                         f"   if pin goto {p}_end else {p}_next")
    s.append(f"{p}_next:                                             if cnt0 goto {p}_cks else {p}_byte")
    s.append(f"{p}_cks:    crc lo flag set                           goto {p}_b7a ; SR <- XOR checksum")
    s.append(f"{p}_end:    set 0=1 timer=TA wait timer               ; end: SDCKB stays low")
    s.append(f"{p}_e1:     set 0=0 timer=TA wait timer")
    s.append(f"{p}_e2:     set 0=1 timer=TA wait timer")
    s.append(f"{p}_e3:     set 0=0 timer=TA wait timer               ; second SDCKA pulse")
    s.append(f"{p}_e4:     set 0=1,1=1 {e4}")
    return s


def rx():
    """Device receiver: frame bytes to tape[BUF...], CNT = bytes received."""
    s = []
    s.append("dv_idle:  set 0=1,1=1 in uio0 wait pin              ; bus released; SDCKA high")
    s.append(f"dv_i1:    ld {BUF} in uio1 wait pin                  ; SDCKB high")
    s.append("dv_i2:    ptr sr                                     ; PTR <- receive buffer")
    s.append("dv_wa:    cnt=4 in uio0 wait !pin                    ; SDCKA falls: start pattern?")
    # count the SDCKB pulses while SDCKA is low, polling the two lines in turn
    s.append("dv_ph:    in uio1                                    if !pin goto dv_pl else dv_pa")
    s.append("dv_pa:    in uio0                                    if pin goto dv_chk else dv_ph")
    s.append("dv_pl:    dec in uio1 wait pin                       goto dv_ph")
    s.append("dv_chk:                                              if cnt0 goto r7h else dv_idle")
    for bit in range(7, -1, -1):
        if bit % 2:   # phase A: SDCKA falls, sample SDCKB
            s.append(f"r{bit}h:      in uio0 wait pin")
            s.append(f"r{bit}l:      in uio0 wait !pin")
            s.append(f"r{bit}s:      in uio1 shift")
        elif bit == 6:
            # first phase B of a byte: SDCKB rises (a bit follows), or SDCKA
            # pulses again with SDCKB low (the end pattern); poll both
            s.append("r6h:      in uio1                                    if pin goto r6l else r6e1")
            s.append("r6e1:     in uio0                                    if pin goto r6e2 else r6h")
            s.append("r6e2:     in uio1                                    if pin goto r6l else r6e3")
            s.append("r6e3:     in uio0                                    if !pin goto dv_eop else r6e2")
            s.append("r6l:      in uio1 wait !pin")
            s.append("r6s:      in uio0 shift")
        else:         # phase B: SDCKB falls, sample SDCKA
            s.append(f"r{bit}h:      in uio1 wait pin")
            s.append(f"r{bit}l:      in uio1 wait !pin")
            if bit:
                s.append(f"r{bit}s:      in uio0 shift")
            else:
                s.append("r0s:      in uio0 shift tape wr inc                 goto r7h ; byte -> buffer")
    # end of frame: wait for the idle bus, then check it
    s.append("dv_eop:   in uio0 wait pin")
    s.append(f"dv_e1:    ld {BUF} in uio1 wait pin                   if cnt0 goto dv_idle else dv_e2")
    s.append("dv_e2:    ptr sr")
    s.append("dv_e3:    crc clr")
    # checksum: replay the buffer through the CRC (XOR of all bytes = 0)
    s.append("dv_rd:    tape rd")
    for k in range(7):
        s.append(f"dv_x{k}:    shift")
    s.append("dv_x7:    shift dec                                  if cnt0 goto dv_ck else dv_rd")
    s.append("dv_ck:    ld %d                                      if crcok goto dv_d0 else dv_idle" % (BUF + 2))
    s.append("dv_d0:    ptr sr")
    s.append("dv_d1:    tape rd                                    ; SR <- destination")
    s.append("dv_d2:    tape rd                                    if match goto dv_d3 else dv_idle")
    s.append("dv_d3:    tape lut                                   ; SR <- LUT[command]")
    s.append("dv_d4:    ptr sr                                     ; PTR <- the answer")
    return s


def main():
    out = [l.rstrip() for l in __doc__.strip().splitlines()]
    out = ["; " + l if l else ";" for l in out]
    out.append("; (generated by gen_maple_bus.py: edit that, not this file)")
    out.append("")
    out.append(".lane maple_host")
    out.append("mt_start: set 0=1,1=1 ptr clr")
    out += tx("mt", "flag0", ("mt_done", ""), "timer=TB wait timer goto mt_frame ; gap")
    out.append("mt_done:  set 0=1,1=1 event")
    out.append("mt_halt:  wait never")
    out.append("")
    out.append(".lane maple_dev")
    out += rx()
    out += tx("dt", "flag1", ("dv_idle", "timer=TB wait timer ; turnaround"), "goto dv_idle")
    print("\n".join(out))


if __name__ == "__main__":
    main()
