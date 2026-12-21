"""Splice demo video: every waveform here is recorded from the chip's golden model
(the RTL matches it on every clock of every test) and decoded independently.
Writes raw frames straight into ffmpeg (no frames on disk)."""
import json, re, subprocess, sys, math
from PIL import Image, ImageDraw, ImageFont, ImageFilter

V = sys.argv[1]                      # .../video
OUT = sys.argv[2]
W, H, FPS = 1920, 1080, 30
BG = (16, 25, 30); PANEL = (28, 36, 42); FG = (236, 240, 242); MUTED = (150, 166, 176)
ACC = (233, 84, 62); TRACE = (142, 201, 230); GOOD = (126, 214, 150); GRID = (44, 56, 64)

def font(path, size, idx=0):
    return ImageFont.truetype(path, size, index=idx)
SERIF = "/System/Library/Fonts/NewYork.ttf"
SANS = "/System/Library/Fonts/HelveticaNeue.ttc"
MONO = "/System/Library/Fonts/Menlo.ttc"
F = {k: font(*v) for k, v in {
    "hero": (SERIF, 150), "h1": (SERIF, 72), "h2": (SERIF, 48), "body": (SANS, 34),
    "small": (SANS, 26), "tiny": (SANS, 22), "bold": (SANS, 34, 1), "kick": (SANS, 24, 1),
    "mono": (MONO, 30), "monos": (MONO, 22), "big": (SERIF, 96), "tile": (SERIF, 84)}.items()}

def canvas():
    return Image.new("RGB", (W, H), BG)

def text(d, xy, s, f, fill=FG, anchor="la"):
    d.text(xy, s, font=f, fill=fill, anchor=anchor)

def wrap(d, s, f, width):
    words, lines, cur = s.split(), [], ""
    for w in words:
        t = (cur + " " + w).strip()
        if d.textlength(t, font=f) > width and cur:
            lines.append(cur); cur = w
        else:
            cur = t
    if cur:
        lines.append(cur)
    return lines

def para(d, xy, s, f, width, fill=FG, lh=1.35):
    x, y = xy
    for ln in wrap(d, s, f, width):
        text(d, (x, y), ln, f, fill); y += int(f.size * lh)
    return y

def kicker(d, s, x=120, y=96):
    w = d.textlength(s, font=F["kick"]) + 28
    d.rectangle([x, y, x + w, y + 42], fill=ACC)
    text(d, (x + 14, y + 8), s, F["kick"], (255, 255, 255))

def ease(t):
    t = max(0.0, min(1.0, t)); return t * t * (3 - 2 * t)

def trace(d, edges, t0, t1, box, color=TRACE, width=3):
    """Draw a digital trace [(t, level)] between times t0..t1 into box (x0,y0,x1,y1)."""
    x0, y0, x1, y1 = box
    sx = (x1 - x0) / (t1 - t0)
    def X(t): return x0 + (t - t0) * sx
    lvl = edges[0][1]; pts = []
    for t, v in edges:
        if t <= t0:
            lvl = v; continue
        if t >= t1:
            break
        pts.append((t, v))
    y = lambda v: y0 if v else y1
    cx = x0; cv = lvl; seg = [(x0, y(cv))]
    for t, v in pts:
        xx = X(t)
        seg += [(xx, y(cv)), (xx, y(v))]; cv = v
    seg.append((x1, y(cv)))
    d.line(seg, fill=color, width=width)

# ------------------------------------------------------------------ data
uart = json.load(open(V + "/uart.json"))
eight = json.load(open(V + "/eight.json"))
layout = Image.open(V + "/layout.jpg").convert("RGB")
pg = Image.open(V + "/playground.png").convert("RGB")

def parse_vcd(p):
    ids, ev, t = {}, {}, 0
    for ln in open(p):
        ln = ln.strip()
        m = re.match(r"\$var wire 1 (\S+) (\S+) \$end", ln)
        if m:
            ids[m.group(1)] = m.group(2); ev[m.group(2)] = []; continue
        if ln.startswith("#"):
            t = int(ln[1:]); continue
        if ln and ln[0] in "01" and ln[1:] in ids:
            ev[ids[ln[1:]]].append((t, int(ln[0])))
    return ev, t
usb_ev, usb_end = parse_vcd(V + "/vcd/usb.vcd")
pk = []
for ln in open(V + "/vcd/usb_dec.txt"):
    m = re.match(r"(\d+)-(\d+) usb_packet-1: (.*)", ln.strip())
    if m:
        pk.append((int(m.group(1)), int(m.group(2)), m.group(3)))
U0, U1 = pk[0][0] - 600, 6411400            # first IN .. SET_CONFIGURATION's status ACK

def hexb(s):
    m = re.search(r"\[(.*)\]", s)
    return [int(x, 16) for x in m.group(1).split()] if m else []
DESC = {1: "device", 2: "configuration", 3: "string", 6: "device qualifier"}
reqs = []                                    # (end time, request, answer)
i = 0
while i < len(pk):
    a, b, s = pk[i]
    if s.startswith("SETUP") and i + 1 < len(pk) and pk[i + 1][2].startswith("DATA0"):
        setup = hexb(pk[i + 1][2]); addr = int(s.split()[2])
        data, j, end, stall = [], i + 2, pk[i + 1][1], False
        while j < len(pk) and not pk[j][2].startswith("SETUP"):
            if pk[j][2].startswith("DATA1") and "IN" in pk[j - 1][2]:
                data += hexb(pk[j][2])
            if pk[j][2] == "STALL":
                stall = True; end = pk[j][1]; break
            end = pk[j][1]; j += 1
            if pk[j - 1][2] == "ACK" and pk[j - 2][2] == "DATA1 [ ]":
                break
        rt, rq = setup[0], setup[1]
        wv = setup[2] | setup[3] << 8; wl = setup[6] | setup[7] << 8
        if rq == 5:
            r, ans = f"SET_ADDRESS {wv}", "ACK"
        elif rq == 6:
            r = f"GET_DESCRIPTOR {DESC.get(wv >> 8, wv >> 8)}" + (f" {wv & 0xFF}" if wv >> 8 == 3 else "") + f", up to {wl} bytes"
            if stall:
                ans = "STALL (right for a full-speed device)"
            elif wv >> 8 == 3 and (wv & 0xFF):
                ans = '"' + bytes(data[2::2]).decode() + '"'
            elif wv >> 8 == 3:
                ans = f"language 0x{data[3]:02X}{data[2]:02X}"
            else:
                ans = f"{len(data)} bytes: " + " ".join(f"{x:02X}" for x in data[:10]) + (" …" if len(data) > 10 else "")
        elif rq == 9:
            r, ans = f"SET_CONFIGURATION {wv}", "ACK"
        else:
            r, ans = f"request {rq}", ""
        if a < U1:
            reqs.append((min(end, U1), f"addr {addr}: {r}", ans))
        i = j if j > i else i + 1
    else:
        i += 1
# the token sigrok calls UNKNOWN right after the STALL is the SETUP of SET_CONFIGURATION
for a, b, s in pk:
    if s.startswith("DATA0 [ 00 09") and a < U1:
        reqs.append((U1 - 1, "addr 23: SET_CONFIGURATION 1", "ACK"))
reqs.sort()

# ------------------------------------------------------------------ scenes
def s_title(t, T):
    im = canvas()
    l = layout.resize((W, int(layout.height * W / layout.width)))
    l = l.point(lambda v: int(v * 0.32))
    im.paste(l, (0, (H - l.height) // 2))
    d = ImageDraw.Draw(im)
    a = ease(t / 1.2)
    kicker(d, "JANE STREET PROTOCOL EMULATOR ASIC COMPETITION", 120, 330)
    text(d, (112, 400), "Splice", F["hero"])
    text(d, (120, 590), "A protocol emulator chip with no CPU.", F["h2"], FG)
    text(d, (120, 665), "IHP 130 nm  ·  Tiny Tapeout 8×4  ·  48 MHz", F["body"], MUTED)
    text(d, (120, 960), "Every waveform in this video is recorded from the chip's cycle-accurate model, which the RTL matches on every clock.", F["small"], MUTED)
    return im

def s_uart(t, T):
    im = canvas(); d = ImageDraw.Draw(im)
    kicker(d, "A PROTOCOL IS A STATE GRAPH")
    text(d, (120, 170), "A UART is four states.", F["h1"])
    d.rectangle([120, 300, 1080, 900], fill=PANEL)
    text(d, (150, 322), "programs/uart_tx.setl", F["tiny"], MUTED)
    lines = [l for l in uart["src"].splitlines() if l.strip() and not l.startswith(";")]
    y = 370
    for k, ln in enumerate(lines):
        col = FG if ":" in ln else MUTED
        m = re.match(r"(\w+:)(.*)", ln)
        if m:
            body = " ".join(m.group(2).split())
            k = min([body.find(w) for w in (" if ", " goto ") if body.find(w) > 0] or [len(body)])
            text(d, (150, y), m.group(1), F["monos"], ACC)
            text(d, (330, y), body[:k], F["monos"], FG)
            if k < len(body):
                y += 34
                text(d, (330, y), body[k:].strip(), F["monos"], MUTED)
        else:
            text(d, (150, y), ln, F["monos"], MUTED)
        y += 46
    para(d, (150, 765), "Each state is one 64-bit record: an entry action, what to wait for, and where to go next. The lane runs the graph; nothing in the silicon knows what a UART is.", F["small"], 880, MUTED)
    # waveform
    e = uart["edges"]["uo0"]; last = max(t for t, v in e)
    t1 = last + 400; frac = ease((t - 1.0) / 4.5)
    d.rectangle([1120, 300, 1800, 900], fill=PANEL)
    text(d, (1150, 322), "pin uo0, 48 MHz, 960 kbaud", F["tiny"], MUTED)
    if frac > 0:
        cut = frac * t1
        trace(d, [(c, v) for c, v in e if c <= cut], 0, max(cut, 1) if frac < 1 else t1,
              (1150, 400, 1150 + int(620 * frac) if frac < 1 else 1770, 470))
    us = t1 / 48.0
    text(d, (1150, 490), "0 µs", F["tiny"], MUTED); text(d, (1770, 490), f"{us:.0f} µs", F["tiny"], MUTED, "ra")
    if t > 5.6:
        text(d, (1150, 560), "decoded by an independent", F["small"], MUTED)
        text(d, (1150, 596), "UART decoder:", F["small"], MUTED)
        text(d, (1150, 650), '"Hello, Splice!"', F["h2"], GOOD)
    return im

# USB: a scrolling window over D+/D-, packet labels, and the requests as they complete
WIN = 26000                                   # ns shown
def s_usb(t, T):
    im = canvas(); d = ImageDraw.Draw(im)
    kicker(d, "THE CHIP IS THE DEVICE")
    text(d, (120, 170), "It enumerates as a USB device. With no CPU.", F["h1"])
    para(d, (124, 268), "Two lanes run USB full speed's chapter 9 as state graphs: one answers tokens on its bit engine, the other parses each SETUP from the tape. The host is an independent USB host model; the packets are decoded by sigrok's own usb_packet decoder.", F["small"], 1680, MUTED)
    p = ease((t - 0.8) / (T - 4.0))
    now = U0 + WIN * 0.8 + p * (U1 - U0 - WIN * 0.8)
    a, b = now - WIN * 0.8, now + WIN * 0.2
    box = (180, 430, 1800, 500); box2 = (180, 530, 1800, 600)
    d.rectangle([120, 400, 1840, 700], fill=PANEL)
    text(d, (140, 450), "D+", F["tiny"], MUTED); text(d, (140, 550), "D−", F["tiny"], MUTED)
    trace(d, usb_ev["DP"], a, b, box, TRACE, 2)
    trace(d, usb_ev["DM"], a, b, box2, (120, 170, 200), 2)
    sx = (box[2] - box[0]) / (b - a)
    for s0, s1, s in pk:
        if s1 < a or s0 > b or s0 > now:
            continue
        x0 = max(box[0], box[0] + (s0 - a) * sx); x1 = min(box[2], box[0] + (s1 - a) * sx)
        d.rectangle([x0, 625, x1, 670], outline=ACC if s.startswith(("SETUP", "DATA0 [ 80", "DATA0 [ 00")) else GRID, width=2)
        lab = s if len(s) < 40 else s[:38] + "…"
        while lab and d.textlength(lab, font=F["tiny"]) > x1 - x0 - 10:
            lab = lab[:-2]
        text(d, (x0 + 6, 634), lab, F["tiny"], FG)
    xn = box[0] + (now - a) * sx
    d.line([(xn, 410), (xn, 690)], fill=ACC, width=2)
    text(d, (1820, 410), f"t = {now / 1000:.1f} µs", F["tiny"], MUTED, "ra")
    y = 730
    shown = [r for r in reqs if r[0] <= now][-7:]
    for e, r, ans in shown:
        text(d, (140, y), r, F["monos"], FG)
        text(d, (1000, y), "→ " + ans, F["monos"], GOOD if ans.startswith('"') else (TRACE if "STALL" not in ans else ACC))
        y += 44
    return im

LANES = [("uo0", "lane 0  UART out, with parity"), ("ui0", "lane 1  UART in"), ("uo1", "lane 2  NEC infrared"),
         ("uo2", "lane 3  Wiegand D0"), ("uo3", "lane 3  Wiegand D1"), ("uo4", "lane 4  DMX512 from the tape"),
         ("uo5", "lane 5  RC servo"), ("uo6", "lane 6  DCC (model railway)"), ("uio1", "lane 7  quadrature A"),
         ("uio2", "lane 7  quadrature B")]
def s_eight(t, T):
    im = canvas(); d = ImageDraw.Draw(im)
    kicker(d, "EIGHT LANES")
    text(d, (120, 170), "Eight protocols at once.", F["h1"])
    para(d, (124, 268), "One protocol per lane on the 8-slot barrel, the host polling and writing the tape throughout. A lane's timing never depends on the others: the barrel provably never stalls a lane. Every output is decoded independently afterwards. (Timers shortened to keep the simulation short.)", F["small"], 1680, MUTED)
    N = eight["cycles"]; frac = ease((t - 0.6) / (T - 2.0))
    S0 = min(e[1][0] for e in eight["edges"].values() if len(e) > 1)
    S0 = max(0, S0 - (N - S0) // 40)
    cut = S0 + max(1, frac * (N - S0))
    y = 400
    for pin, lab in LANES:
        e = eight["edges"][pin]
        text(d, (120, y + 6), lab, F["tiny"], MUTED)
        trace(d, [(c, v) for c, v in e if c <= cut], S0, N, (560, y, 1800, y + 34), TRACE, 2)
        if frac < 1:
            d.rectangle([560 + (1240 * (cut - S0) / (N - S0)) + 2, y - 2, 1802, y + 36], fill=BG)
        y += 60
    text(d, (1800, y + 4), f"{(N - S0) / 48000:.1f} ms at 48 MHz", F["tiny"], MUTED, "ra")
    return im

BLIND = ["EM4100 RFID", "EM4305 RFID", "RFM12 radio", "nRF24L01 radio", "DS1307 clock", "RTC-8564 clock",
         "PT2262 remote", "ADF435x synthesizer", "MXC6225XU sensor", "Wii Nunchuk", "ADE7758 meter",
         "Seven-segment display", "AVR PDI programming", "AC'97 audio link", "TCA6408A I/O expander",
         "ATSHA204A crypto", "93xx EEPROM", "Dreamcast Maple Bus"]
def s_blind(t, T):
    im = canvas(); d = ImageDraw.Draw(im)
    kicker(d, "THE BLIND TRIAL")
    text(d, (120, 170), "18 of 18 protocols written blind pass.", F["h1"])
    para(d, (124, 268), "A public random beacon drew each protocol from sigrok's catalogue after the pool and rules were committed. A fresh author with only the documents wrote each one. Each passes the golden model, sigrok's own decoder, and the RTL in lockstep.", F["small"], 1680, MUTED)
    for k, name in enumerate(BLIND):
        col, row = k // 6, k % 6
        x, y = 140 + col * 560, 430 + row * 86
        a = ease((t - 0.8 - k * 0.22) / 0.4)
        if a <= 0:
            continue
        d.rectangle([x, y, x + 520, y + 66], fill=PANEL)
        text(d, (x + 24, y + 18), name, F["body"], FG)
        text(d, (x + 496, y + 18), "pass", F["bold"], GOOD, "ra")
    return im

TILES = [("67", "protocol tests on the RTL, every lane and engine register compared with the golden model on every clock"),
         ("62", "waveforms judged by 50 of sigrok's own protocol decoders, software this project did not write"),
         ("11 M", "clocks of constrained-random co-simulation on all eight lanes, zero mismatches"),
         ("102", "programs in 63 protocol families, all loaded after reset, none needing a silicon change")]
def s_verify(t, T):
    im = canvas(); d = ImageDraw.Draw(im)
    kicker(d, "VERIFICATION")
    text(d, (120, 170), "Checked by things the author didn't write.", F["h1"])
    for k, (n, s) in enumerate(TILES):
        a = ease((t - 0.5 - k * 0.5) / 0.5)
        if a <= 0:
            continue
        x, y = 120 + (k % 2) * 860, 330 + (k // 2) * 330
        d.rectangle([x, y, x + 820, y + 290], fill=PANEL)
        text(d, (x + 40, y + 30), n, F["tile"], ACC)
        para(d, (x + 40, y + 150), s, F["small"], 740, FG)
    text(d, (120, 1000), "Plus formal proofs that the barrel never stalls a lane, the IHP SRAM models, and gate-level simulation of the routed netlist.", F["small"], MUTED)
    return im

def s_play(t, T):
    im = canvas(); d = ImageDraw.Draw(im)
    kicker(d, "TRY IT")
    text(d, (120, 170), "Run the chip's model in your browser.", F["h1"])
    z = 1.0 + 0.06 * ease(t / T)
    w = int(1500 * z); h = int(pg.height * w / pg.width)
    p = pg.resize((w, h)).crop((0, 0, min(w, 1680), min(h, 690)))
    im.paste(p, (120, 290))
    d.rectangle([120, 290, 120 + p.width, 290 + p.height], outline=GRID, width=2)
    text(d, (120, 1010), "dhruvauppaluri.github.io/Dhruva-Uppaluri-JaneStreetASIC/playground", F["body"], TRACE)
    return im

def s_layout(t, T):
    z = 1.0 + 2.2 * ease(t / T)
    cw, ch = layout.width / z, layout.width / z * H / W
    cx = layout.width * (0.5 + 0.12 * ease(t / T)); cy = layout.height * 0.45
    box = (cx - cw / 2, cy - ch / 2, cx + cw / 2, cy + ch / 2)
    im = layout.crop(tuple(int(v) for v in box)).resize((W, H))
    ov = Image.new("RGB", (W, 260), BG)
    im.paste(Image.blend(im.crop((0, H - 260, W, H)), ov, 0.82), (0, H - 260))
    d = ImageDraw.Draw(im)
    text(d, (120, H - 220), "The layout: signed off at 48 MHz.", F["h2"])
    text(d, (120, H - 140), "38.6k standard cells beside two IHP SRAMs (state records, 2 KB tape)  ·  65% of the 8×4 tile  ·  zero DRC  ·  LVS clean", F["small"], MUTED)
    return im

def s_end(t, T):
    im = canvas(); d = ImageDraw.Draw(im)
    text(d, (W // 2, 380), "Splice", F["big"], FG, "ma")
    text(d, (W // 2, 520), "github.com/dhruvauppaluri/Dhruva-Uppaluri-JaneStreetASIC", F["body"], TRACE, "ma")
    text(d, (W // 2, 580), "playground: dhruvauppaluri.github.io/Dhruva-Uppaluri-JaneStreetASIC/playground", F["small"], MUTED, "ma")
    text(d, (W // 2, 700), "Not fabricated yet: everything shown is simulation of the RTL, its golden model and the routed layout.", F["small"], MUTED, "ma")
    return im

SCENES = [(s_title, 6), (s_uart, 10), (s_usb, 26), (s_eight, 11), (s_blind, 10),
          (s_verify, 9), (s_play, 7), (s_layout, 9), (s_end, 6)]

if OUT == "preview":
    for fn, T in SCENES:
        fn(T * 0.85, T).save(f"{V}/prev_{fn.__name__}.png")
    sys.exit(0)

ff = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                       "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-preset", "slow",
                       "-crf", "26", "-pix_fmt", "yuv420p", "-movflags", "+faststart", OUT], stdin=subprocess.PIPE)
black = Image.new("RGB", (W, H), (0, 0, 0))
for fn, T in SCENES:
    n = int(T * FPS)
    for k in range(n):
        t = k / FPS
        im = fn(t, T)
        f = min(1.0, t / 0.4, (T - t) / 0.4)
        if f < 1:
            im = Image.blend(black, im, max(0.0, f))
        ff.stdin.write(im.tobytes())
    print(fn.__name__, "done", flush=True)
ff.stdin.close(); ff.wait()
print("wrote", OUT)
