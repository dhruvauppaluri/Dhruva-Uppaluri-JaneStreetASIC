"""Host side of programs/can_tx.setl."""


def header(ident, dlc, rtr=0):
    """3 header bytes: 5 zero pad bits, SOF, ID[10:0], RTR, IDE=0, r0=0, DLC[3:0]."""
    bits = [0] * 5 + [0] + [(ident >> i) & 1 for i in range(10, -1, -1)] + [rtr, 0, 0]
    bits += [(dlc >> i) & 1 for i in range(3, -1, -1)]
    return [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, 24, 8)]


def crc15(bits):
    crc = 0
    for b in bits:
        fb = ((crc >> 14) & 1) ^ b
        crc = (crc << 1) & 0x7FFF
        if fb:
            crc ^= 0x4599
    return crc


def frame(ident, data, rtr=0):
    """TX bytes for one data frame."""
    return header(ident, len(data), rtr) + list(data)


def rx_table():
    """The length table of programs/can_rx.setl (its LBASE page): the control
    byte [ID0 RTR IDE r0 DLC3..0] -> data bytes (0 for remote and extended
    frames, DLC values above 8 mean 8)."""
    t = bytearray(256)
    for c in range(256):
        rtr, ide, dlc = (c >> 6) & 1, (c >> 5) & 1, c & 0xF
        t[c] = 0 if (rtr or ide) else min(dlc, 8)
    return bytes(t)


def rx_bytes(ident, data, rtr=0):
    """What can_rx.setl pushes for a frame: [SOF ID10 ID9, ID8..ID1,
    ID0 RTR IDE r0 DLC, data...] (the first byte's low 3 bits)."""
    bits = [0] + [(ident >> i) & 1 for i in range(10, -1, -1)] + [rtr, 0, 0]
    bits += [(len(data) >> i) & 1 for i in range(3, -1, -1)]
    a = int("".join(map(str, bits[0:3])), 2)
    b = int("".join(map(str, bits[3:11])), 2)
    c = int("".join(map(str, bits[11:19])), 2)
    return [a, b, c] + list(data)


def wire_bits(ident, data, rtr=0, bad_crc=False):
    """The stuffed bit stream of a data frame from SOF to the CRC delimiter,
    then ACK slot (recessive), ACK delimiter and EOF: for testbench senders."""
    body = [0] + [(ident >> i) & 1 for i in range(10, -1, -1)] + [rtr, 0, 0]
    body += [(len(data) >> i) & 1 for i in range(3, -1, -1)]
    for v in data:
        body += [(v >> i) & 1 for i in range(7, -1, -1)]
    crc = crc15(body) ^ (1 if bad_crc else 0)
    body += [(crc >> i) & 1 for i in range(14, -1, -1)]
    out, run, last = [], 0, None
    for b in body:
        out.append(b)
        run = run + 1 if b == last else 1
        last = b
        if run == 5:
            out.append(1 - b)
            last, run = 1 - b, 1
    return out + [1, 1, 1] + [1] * 7
