"""Writes docs/PROTOCOLS.md, the protocol library catalogue, from programs/*.setl.

    PYTHONPATH=tools python3 -m setl.catalog > docs/PROTOCOLS.md

Per program: its family, what it does (the first line of its header), its size
in records, whether it needs a full lane (bit engine, or the wider CRC/FIFOs),
whether it runs with no host in the data path, and the tests that run it.
"""
import glob
import os
import re

from .asm import assemble

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")

# family, and a hostless note where the program serves or produces data alone
FAMILY = {
    "uart_tx": "UART", "uart_rx": "UART", "uart_rx_autobaud": "UART",
    "uart_tx_par": "UART", "uart_rx_par": "UART",
    "modbus_tx": "Modbus RTU", "modbus_rx": "Modbus RTU",
    "dmx_tx": "DMX512", "dmx_rx": "DMX512",
    "lin_master": "LIN", "lin_slave": "LIN",
    "spi_ctrl": "SPI", "spi_target": "SPI", "spi_flash": "SPI NOR flash",
    "i2c_ctrl": "I2C", "i2c_target": "I2C", "i2c_target_host": "I2C", "i2c_eeprom": "I2C",
    "i2c_sniff": "I2C", "i2c_learn": "I2C",
    "onewire_ctrl": "1-Wire", "onewire_target": "1-Wire",
    "usb_ls_tx": "USB low speed", "usb_ls_tx_48mhz": "USB low speed", "usb_ls_rx": "USB low speed",
    "usb_fs_tx": "USB full speed", "usb_fs_rx": "USB full speed",
    "eth_tx": "10BASE-T", "eth_rx": "10BASE-T", "eth_link": "10BASE-T",
    "can_tx": "CAN", "can_rx": "CAN", "jtag": "JTAG", "swd": "SWD",
    "ps2_rx": "PS/2", "ps2_dev": "PS/2",
    "ws2812": "WS2812 LEDs", "manchester_tx": "Manchester",
    "nec_tx": "NEC infrared", "nec_rx": "NEC infrared", "carrier": "Clocks / IR carrier",
    "dcc_tx": "DCC (model railway)",
    "wiegand_tx": "Wiegand", "wiegand_rx": "Wiegand",
    "arinc429_tx": "ARINC 429", "arinc429_rx": "ARINC 429",
    "mil1553_tx": "MIL-STD-1553", "mil1553_rx": "MIL-STD-1553",
    "cec_tx": "HDMI-CEC", "cec_rx": "HDMI-CEC",
    "mdio_ctrl": "MDIO", "mdio_phy": "MDIO",
    "i2s_tx": "I2S audio", "i2s_tape": "I2S audio",
    "sent_tx": "SENT (SAE J2716)", "pulse_capture": "SENT (SAE J2716)",
    "dht_sensor": "DHT22", "dht_ctrl": "DHT22",
    "hdlc_tx": "HDLC / AX.25",
    "servo_pwm": "RC servo PWM", "quad_enc": "Quadrature encoder", "quad_dec": "Quadrature encoder",
    "hx711": "HX711 ADC", "ssi_ctrl": "SSI encoder", "ssi_enc": "SSI encoder",
    "dali_tx": "DALI", "dali_rx": "DALI",
    "selftest_loopback": "Self-test",
    "usb_dev": "USB full speed", "usb_ctl": "USB full speed",
    "smbus_ctrl": "SMBus / PMBus", "irda_tx": "IrDA SIR",
    "rc5_tx": "RC-5 infrared", "rc5_rx": "RC-5 infrared",
    "nmea_tx": "NMEA 0183", "pd_tx": "USB Power Delivery", "pd_rx": "USB Power Delivery",
    "iso7816_card": "ISO 7816 smart card", "sr595": "Shift registers (74HC595/165)",
    "sr165": "Shift registers (74HC595/165)", "tm1637": "TM1637 LED driver", "qi_tx": "Qi wireless power", "ppm_tx": "RC PPM", "step_dir": "Stepper STEP/DIR",
}
HOSTLESS = {
    "dmx_tx": "universe from the tape, forever", "dmx_rx": "universe into the tape",
    "lin_slave": "responses from a tape table", "onewire_target": "ROM and scratchpad in the tape",
    "i2c_eeprom": "registers in the tape", "i2c_learn": "learns a device into the tape",
    "usb_fs_tx": "packet from the tape", "eth_tx": "frame from the tape",
    "eth_rx": "frame into the tape", "eth_link": "link pulses, frame from the tape",
    "mdio_phy": "registers in the tape", "spi_flash": "image in the tape",
    "i2s_tape": "sample loop from the tape", "dht_sensor": "reading in the tape",
    "hdlc_tx": "frame from the tape", "ssi_enc": "position in the tape",
    "carrier": "free-running",
    "usb_dev": "enumerates; descriptors in the tape", "iso7816_card": "ATR from the tape", "ppm_tx": "channels from the tape, forever", "usb_ctl": "chapter 9 requests from the tape",
}
# written blind (docs/blind/): drawn by a public random beacon, written by an
# author who had only the documentation
BLIND = {
    "ds1307": "DS1307 RTC", "rtc8564": "RTC-8564", "em4100": "EM4100 RFID",
    "nrf24l01": "nRF24L01", "rfm12": "RFM12", "rc_encode": "PT2262 remote (rc_encode)",
    # round 2
    "adf435x": "ADF435x PLL synthesizer", "mxc6225xu": "MXC6225XU accelerometer",
    "nunchuk": "Wii Nunchuk", "ade77xx": "ADE77xx energy meter",
    "seven_segment": "Seven-segment display", "avr_pdi": "AVR PDI programming",
    "ac97": "AC'97 audio link", "tca6408a": "TCA6408A I/O expander",
    "atsha204a": "ATSHA204A crypto device", "eeprom93xx": "93xx Microwire EEPROM",
    "maple_bus": "Maple Bus (Dreamcast)", "em4305": "EM4305 RFID (reader side)",
}
FAMILY.update(BLIND)
ENGINE_OPS = re.compile(r"\b(ser|des|be on|be off|be rx|be tx|stuff on|stuff off)\b")


def tests_for(name):
    """The test functions that load programs/<name>.setl, directly or through a
    helper function in the same file."""
    hits = set()
    for f in glob.glob(os.path.join(ROOT, "test", "*.py")):
        if os.path.basename(f) == "stress.py":     # sweeps, not tests
            continue
        txt = open(f).read()
        funcs = {}
        for part in re.split(r"\n(?=(?:async )?def \w+\()", txt):
            m = re.match(r"(?:async )?def (\w+)\(", part)
            if m:
                funcs[m.group(1)] = part
        users = [fn for fn, body in funcs.items()
                 if f'"{name}.setl"' in body or f"'{name}.setl'" in body
                 or f'"blind/{name}.setl"' in body]
        for fn in users:
            if fn in ("src", "prog"):
                continue
            callers = [t for t, body in funcs.items() if t != fn and re.search(rf"\b{fn}\(", body)]
            if fn.startswith("test_") or not callers:
                hits.add(fn)
            hits.update(callers)
    if name == "selftest_loopback":
        hits.add("examples/selftest.py (CI, golden model)")
    return sorted(hits)


# protocols served by another program's configuration (tested as such)
CONFIGS = [
    ("MIDI", "uart_tx, uart_rx", "31250 bit/s 8N1: TA = 767 ticks at 48 MHz, 2-lane barrel", "midi"),
    ("IrDA SIR", "uart_rx", "receive: TB = bit + 3/32 bit - 2 samples each pulse on RXD", "irda"),
]


def _headline(text, cap=140):
    """What a program is: its header up to the first ':', '.' or ';' (followed by a
    space) outside parentheses, cut at a word boundary after `cap` characters."""
    depth = 0
    for i, ch in enumerate(text):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif ch in ":.;" and depth == 0 and (i + 1 == len(text) or text[i + 1] == " "):
            text = text[:i]
            break
    text = text.strip().rstrip(".;:, ")
    if len(text) > cap:
        text = text[:cap].rsplit(" ", 1)[0] + " …"
    return text


def main():
    rows = []
    for path in sorted(glob.glob(os.path.join(ROOT, "programs", "*.setl")) +
                       glob.glob(os.path.join(ROOT, "programs", "blind", "*.setl"))):
        name = os.path.splitext(os.path.basename(path))[0]
        txt = open(path).read()
        while True:
            try:
                img, _, _ = assemble(txt)
                break
            except Exception as e:      # a constant its test supplies (src(..., NB=...)):
                m = re.search(r"bad number '([A-Za-z_]\w*)'", str(e))
                if not m:               # any value counts the same records
                    raise
                txt = f".const {m.group(1)} 1\n" + txt
        # the header's first paragraph (comment lines up to a blank comment line)
        para = []
        for line in txt.splitlines():
            if not line.startswith(";") or "GENERATED" in line:
                if para:
                    break
                continue
            t = line.lstrip("; ").strip()
            if not t:
                if para:
                    break
                continue
            para.append(t)
        first = " ".join(para)
        first = re.sub(r"^(generates? (programs/)?\S+|generated by \S+)\s*:?\s*", "", first, flags=re.I)
        first = re.sub(r"^" + re.escape(name) + r"(\.setl)?\s*(--|:)\s*", "", first, flags=re.I)
        first = re.sub(r"\s*\(generated by [^)]*\)|,?\s*generated by \S+?\.py\b", "", first, flags=re.I)
        head = _headline(first)
        full = bool(ENGINE_OPS.search(re.sub(r";.*", "", txt)))
        tests = tests_for(name)
        if name in BLIND:   # registered in the protocol suite as blind_<key>
            bt = open(os.path.join(ROOT, "test", f"blind_{name}.py")).read()
            keys = re.findall(r'"(\w+)":', re.search(r"^TESTS = \{(.*)\}", bt, re.M).group(1))
            tests = ["blind_" + k for k in keys]
        rows.append((FAMILY.get(name, "?"), name, head, len(img), full, HOSTLESS.get(name, ""),
                     tests))
    fams = sorted(({r[0] for r in rows} | {c[0] for c in CONFIGS}) - {"Self-test", "Clocks / IR carrier"})
    print("# Splice protocol library\n")
    print("Generated by `tools/setl/catalog.py` from the programs' own headers; do not edit by hand.\n")
    print(f"**{len(rows)} programs, {len(fams)} protocol families.** Every program is a state graph "
          "(one 64-bit record per state) that runs on any lane unless it needs a bit engine "
          "(lanes 0-1). Every one listed with a test is checked on the RTL with the golden model "
          "in lockstep and against an independent decoder or device model "
          "([VERIFICATION.md](VERIFICATION.md)). Programs marked *(blind)* were written by "
          f"authors who had only the documentation ([blind trial](blind/RESULTS.md)): {len(BLIND)} of "
          f"{len(BLIND)} pass the model, sigrok's own decoder and the RTL.\n")
    print("| family | program | what it does | records | lane | runs with no host | tests |")
    print("|---|---|---|---:|---|---|---|")
    for fam, name, head, n, full, hl, tests in sorted(rows):
        rel = f"blind/{name}" if name in BLIND else name
        tag = " *(blind)*" if name in BLIND else ""
        print(f"| {fam} | [`{name}`](../programs/{rel}.setl){tag} | {head} | {n} | "
              f"{'0-1 (engine)' if full else 'any'} | {hl} | {', '.join(tests)} |")
    print("\nProtocols served by configuring another program:\n")
    print("| family | programs | configuration | tests |")
    print("|---|---|---|---|")
    for fam, progs, how, test in CONFIGS:
        print(f"| {fam} | {progs} | {how} | {test} |")
    print(f"\nTotal: {sum(r[3] for r in rows)} records for all {len(rows)} programs "
          f"(the record memory holds 512 at a time).")


if __name__ == "__main__":
    main()
