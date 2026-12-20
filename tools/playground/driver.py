"""The Splice playground's engine: runs a program on the golden model
(tools/setl/model.py, the same model the RTL is compared with on every clock)
and returns the pin waveforms, the timing listing and a decode.

Runs in the browser under Pyodide (docs/playground/index.html, built by
tools/playground/build.py) and under ordinary Python:

    PYTHONPATH=tools:test python3 tools/playground/driver.py uart
"""
import json
import sys

from setl import isa, timing
from setl.asm import assemble
from setl.host import Setl, dmx_residue, nmea_hex_table
from setl.simbus import ModelBus

import protodec as pd

MHZ = 48.0


def _uart(edges, bc, par="none"):
    return [(c, v) for c, v, *_ in pd.uart_decode(edges, bc, par=par)]


def _bytes_text(vals):
    s = " ".join(f"{v:02X}" for v in vals)
    txt = "".join(chr(v) if 32 <= v < 127 else "." for v in vals)
    return f"{s}\n\"{txt}\""


# Each example: the program file, what the data field means, defaults, how to
# set the chip up, which pins to show and how to decode them.
EXAMPLES = {
    "uart": dict(
        title="UART 8N1 transmitter", file="uart_tx.setl", data="Hello, Splice!",
        ta=24, tb=0, cycles=0, pins=["uo0"],
        about="Bytes from the host FIFO, 8N1, LSB first. TA+1 ticks a bit: TA=24 is 25 ticks "
              "x 2 clocks = 960 kbaud at 48 MHz."),
    "nmea": dict(
        title="NMEA 0183 sentence, checksum made on chip", file="nmea_tx.setl",
        data="GPGGA,123519,4807.038,N,01131.000,E,1,08", ta=19, tb=0, cycles=0, pins=["uo0"],
        about="The lane sends '$', the body, '*', the XOR checksum as two hex digits (the CRC unit "
              "as an 8-bit XOR, a hex table on the tape) and CR LF."),
    "modbus": dict(
        title="Modbus RTU, CRC-16 appended on chip", file="modbus_tx.setl",
        data="01 03 00 00 00 0A", ta=24, tb=0, cycles=0, pins=["uo0"],
        about="A Modbus request from the FIFO; when the FIFO runs dry the lane appends the "
              "CRC-16 (poly 0xA001) its CRC unit computed on the way out."),
    "ws2812": dict(
        title="WS2812 LEDs", file="ws2812.setl", data="10 80 FF 00 5A A5", ta=9, tb=9, cycles=0,
        pins=["uo0"],
        about="GRB bytes for a strip: a 0 is a TA+1-tick high, a 1 is (TA+1)+(TB+1) ticks. "
              "TA=TB=9 gives 0.42 / 0.83 us at 48 MHz, the WS2812 timing."),
    "dmx": dict(
        title="DMX512 universe from the tape, forever", file="dmx_tx.setl",
        data="00 FF 80 40 20 10 08 04 02 01", ta=7, tb=199, cycles=0, pins=["uo0"],
        about="Break, mark-after-break, then the start code and slots read from the tape, with no "
              "host. The slot count is an LFSR residue, not a counter (scaled: 8 ticks a bit)."),
    "servo": dict(
        title="RC servo pulses", file="servo_pwm.setl", data="00 08 10", ta=199, tb=799,
        cycles=0, pins=["uo0"],
        about="Each byte from the FIFO sets the next pulse: TA+1 ticks plus v units (scaled down "
              "so it fits the view: real servos use TA for 1 ms)."),
    "quad": dict(
        title="Quadrature encoder", file="quad_enc.setl", data="10 8A 05", ta=9, tb=0,
        cycles=0, pins=["uo0", "uo1"],
        about="Each byte is a move: bits 6..0 the count, bit 7 the direction. A and B step "
              "through the Gray code one state per TA+1 ticks."),
    "carrier": dict(
        title="Square wave / IR carrier", file="carrier.setl", data="", ta=7, tb=12,
        cycles=2000, pins=["uo0"],
        about="Two states: high for TA+1 ticks, low for TB+1. The listing below gives each "
              "state's exact duration."),
}


def parse_data(kind, text):
    text = text.strip()
    if kind in ("uart", "nmea"):
        return list(text.encode())
    return [int(t, 16) for t in text.replace(",", " ").split()] if text else []


def setup(name, chip, syms, ta, tb, data):
    """Configure lane 0 for the example; returns bytes still to push."""
    C = isa.CTRL_CRC
    if name == "uart":
        chip.config_lane(0, start=syms["uart_tx"], ta=ta, outmap=["uo0"])
    elif name == "nmea":
        chip.write_tape(0x100, nmea_hex_table())
        chip.config_lane(0, start=syms["nmea_tx"], ta=ta, outmap=["uo0"], ctrl=C)
        chip.config_crc(0, poly=0x80, init=0)
        chip.config_tape(0, pbase=0, lbase=1)
    elif name == "modbus":
        chip.config_lane(0, start=syms["modbus_tx"], ta=ta, outmap=["uo0"], ctrl=C)
        chip.config_crc(0, poly=0xA001, init=0xFFFF, residue=0)
    elif name == "ws2812":
        chip.config_lane(0, start=syms["ws2812"], ta=ta, tb=tb, msb=True, outmap=["uo0"], outinit=0)
    elif name == "dmx":
        frame = bytes(data[:1] or [0]) + bytes(data[1:])
        n = len(frame) - 1
        chip.write_tape(0x000, frame + bytes(8))
        chip.config_lane(0, start=syms["dmx_tx"], ta=ta, tb=tb, outmap=["uo0"],
                         ctrl=C | isa.CTRL_CRC_IN)
        chip.config_crc(0, poly=0xB400, init=0xACE1, residue=dmx_residue(max(n, 1)))
        chip.config_tape(0, pbase=0)
        return []
    elif name == "servo":
        chip.config_lane(0, start=syms["servo_pwm"], ta=ta, tb=tb, outmap=["uo0"])
    elif name == "quad":
        chip.config_lane(0, start=syms["q00"], ta=ta, msb=True, outmap=["uo0", "uo1"],
                         outinit=0, match=0, mask=0x7F)
    elif name == "carrier":
        chip.config_lane(0, start=syms["carrier"], ta=ta, tb=tb, outmap=["uo0"])
    return data


class RecBus(ModelBus):
    """A model bus that calls `hook` after every clock, including the clocks
    a host SPI transaction takes, so no pin change is missed."""
    hook = None

    def step(self, n=1):
        for _ in range(n):
            super().step(1)
            if self.hook:
                self.hook()


def run(name, src, data_text, ta, tb, cycles=0):
    ex = EXAMPLES[name]
    image, syms, _ = assemble(src)
    bus = RecBus(clk_hz=MHZ * 1e6)
    chip = Setl(bus.xfer)
    chip.load_image(image)
    data = parse_data(name, data_text)
    rest = setup(name, chip, syms, ta, tb, data)
    head, rest = rest[:8], rest[8:]                  # lane 0's TX FIFO holds 8
    if head:
        chip.push(0, head)
    # record from here
    c = bus.chip
    pins = ex["pins"]
    rec = {p: [] for p in pins}
    last = {p: None for p in pins}
    t0 = bus.cycles

    def level(p):
        uo, out, oe = c.outputs()
        if p.startswith("uio"):
            k = int(p[3:])
            return (((out | (~oe & 0xFF)) & bus.ext) >> k) & 1
        return (uo >> int(p[2:])) & 1

    def sample():
        for p in pins:
            v = level(p)
            if v != last[p]:
                rec[p].append((bus.cycles - t0, v))
                last[p] = v

    sample()
    bus.hook = sample
    chip.run(1)
    if not cycles:
        bits = 12 if name not in ("ws2812", "quad") else 1
        per = (ta + 1) * 2
        cycles = {"ws2812": 2 * 8 * (ta + tb + 4) * max(len(data), 1) + 3000,
                  "quad": 2 * (ta + 1) * sum(d & 0x7F for d in data) + 3000,
                  "servo": sum(2 * (ta + tb + 8 + 96 * d) for d in data) + 2 * (ta + tb) + 2000,
                  "dmx": 2 * (tb + 1 + (ta + 1) * 11 * (len(data) + 2)) * 2 + 4000,
                  }.get(name, per * bits * (len(data) + 6) + 2000)
    cycles = min(cycles, 400_000)
    pending = list(rest)
    step = 16
    while bus.cycles - t0 < cycles:
        if pending and (bus.cycles - t0) % 512 < step:
            st = chip.status(0)
            room = 8 - st["tx"]
            if room > 0:
                chip.push(0, pending[:room])
                pending = pending[room:]
        bus.step(step)
    bus.hook = None
    end = bus.cycles - t0
    listing = timing.annotate(image, syms, ta=ta, tb=tb, lanes=2, mhz=MHZ)
    return dict(edges=rec, cycles=end, listing=listing, records=len(image),
                decode=decode(name, rec, ta, tb, data), mhz=MHZ, pins=pins)


def decode(name, rec, ta, tb, data):
    e = rec[next(iter(rec))]
    bc = 2 * (ta + 1)
    try:
        if name in ("uart", "nmea", "modbus"):
            got = [v for _, v in _uart(e, bc)]
            out = "UART decode (independent decoder, test/protodec.py):\n" + _bytes_text(got)
            if name == "modbus" and len(got) >= 3:
                crc = pd.crc16_modbus(got[:-2]) if hasattr(pd, "crc16_modbus") else None
                if crc is None:
                    crc = 0xFFFF
                    for v in got[:-2]:
                        crc ^= v
                        for _ in range(8):
                            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
                ok = got[-2] == crc & 0xFF and got[-1] == crc >> 8
                out += f"\nCRC-16 on the wire {got[-1]:02X}{got[-2]:02X}: {'correct' if ok else 'WRONG'}"
            if name == "nmea" and got:
                body = bytes(got)
                out += f"\n{body!r}"
            return out
        if name == "ws2812":
            w = pd.Wave(e)
            highs = [n for _, n in w.pulses(1)]
            bits = [1 if h > 2 * (ta + 1 + (tb + 1) // 2) else 0 for h in highs]
            vals = [sum(bits[8 * k + i] << (7 - i) for i in range(8)) for k in range(len(bits) // 8)]
            leds = [f"LED {k}: R={vals[3*k+1]:02X} G={vals[3*k]:02X} B={vals[3*k+2]:02X}"
                    for k in range(len(vals) // 3)]
            return "WS2812 decode (GRB on the wire):\n" + "\n".join(leds)
        if name == "servo":
            w = pd.Wave(e)
            return "High pulses (clocks): " + ", ".join(str(n) for _, n in w.pulses(1))
        if name == "dmx":
            fr = pd.dmx_decode(e, bc)
            if fr:
                return f"DMX512 frames decoded: {len(fr)}; first: start code {fr[0][0]:02X}, " \
                       f"slots {' '.join(f'{v:02X}' for v in fr[0][1])}"
            return "no complete DMX frame in the window"
        if name == "quad":
            A, B = pd.Wave(rec["uo0"]), pd.Wave(rec["uo1"])
            order = [(0, 0), (1, 0), (1, 1), (0, 1)]
            st, n = (0, 0), 0
            for t in sorted(set(A.t[1:] + B.t[1:])):
                nx = (A.at(t), B.at(t))
                n += 1 if (order.index(nx) - order.index(st)) % 4 == 1 else -1
                st = nx
            return f"Quadrature position after all moves: {n}"
        if name == "carrier":
            w = pd.Wave(e)
            hi = sorted({n for _, n in w.pulses(1)})
            lo = sorted({n for _, n in w.pulses(0)})
            return f"high {hi} clocks, low {lo} clocks (listing: TA+1, TB+1 ticks of 2 clocks)"
    except Exception as ex:          # a user's edited program may not decode
        return f"(no decode: {ex})"
    return ""


def run_json(name, src, data_text, ta, tb, cycles=0):
    try:
        return json.dumps(run(name, src, data_text, int(ta), int(tb), int(cycles or 0)))
    except Exception as ex:
        return json.dumps({"error": f"{type(ex).__name__}: {ex}"})


if __name__ == "__main__":
    import os
    name = sys.argv[1] if len(sys.argv) > 1 else "uart"
    ex = EXAMPLES[name]
    root = os.path.join(os.path.dirname(__file__), "..", "..", "programs")
    r = run(name, open(os.path.join(root, ex["file"])).read(), ex["data"], ex["ta"], ex["tb"],
            ex["cycles"])
    print(r["decode"])
    print(r["listing"])
    print({p: len(v) for p, v in r["edges"].items()}, "edges in", r["cycles"], "clocks")
