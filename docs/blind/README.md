# Blind trial: protocols Splice was not written for

Committed **before** the draw (2026-12-20), so the pool and the rule cannot be
chosen after seeing the result.

## Pool

Every protocol decoder in sigrok-cli 0.7.2 / libsigrokdecode 0.5.3 (the
ubuntu 24.04 package) that reads digital pins, fits the chip's pins, and is
**not** already in Splice's library or test suite: 55 decoders,
sorted by name.

Left out: decoders for families the library already has (UART, SPI, I2C,
1-Wire, CAN, USB, JTAG, SWD, PS/2, CEC, DALI, DMX512, LIN, MDIO, MIDI,
Modbus, NEC, RC-5, I2S, Qi, Wiegand, USB PD, SPI flash, 24xx EEPROM, AM230x,
stepper, WS281x, SSI, PWM), parallel buses wider than the pins (parallel,
gpib, ieee488, lpc, z80, mcs48), trace ports (arm_etmv3, arm_itm, arm_tpiu),
analog or radio front ends (ook, ook_oregon, ook_vis, aud), filters and
meta-decoders (i2cdemux, i2cfilter, jitter, timing, guess_bitrate,
signature), MIPI DSI, and SD cards over SPI (sdcard_spi), which the author
already found does not fit the tape (one pointer page per lane).

```
 0 ac97
 1 ade77xx
 2 adf435x
 3 adns5020
 4 amulet_ascii
 5 atsha204a
 6 avr_isp
 7 avr_pdi
 8 cc1101
 9 counter
10 dcf77
11 ds1307
12 ds2408
13 ds243x
14 ds28ea00
15 edid
16 eeprom93xx
17 em4100
18 em4305
19 enc28j60
20 flexray
21 graycode
22 hdcp
23 iec
24 ir_rc6
25 jtag_ejtag
26 jtag_stm32
27 lm75
28 maple_bus
29 max7219
30 microwire
31 miller
32 mlx90614
33 morse
34 mrf24j40
35 mxc6225xu
36 nes_gamepad
37 nrf24l01
38 nunchuk
39 pan1321
40 pca9571
41 rc_encode
42 rfm12
43 rtc8564
44 sda2506
45 sdcard_sd
46 seven_segment
47 spdif
48 st7735
49 swim
50 t55xx
51 tca6408a
52 tdm_audio
53 tlc5620
54 x2444m
```

## Draw

drand mainnet (chain `default`, 30 s rounds), **round 6743379**, which did not
exist when this file was committed.  With `rnd` = that round's `randomness`
(hex), for k = 0, 1, 2, ...: index = int(sha256(f"{rnd}:{k}"), 16) mod
55; skip repeats; the first **6** distinct indices are the trial.

## Authors

Each drawn protocol is written by a fresh agent (Claude, in a new context)
that may read the documentation (`docs/ARCHITECTURE.md`, `docs/TUTORIAL.md`,
`docs/DESIGN.md`), the tools (`tools/setl/`), the test bench
(`test/protobench.py`, `test/run_blind.py`) and the protocol's own
specification, but **not** the existing programs (`programs/`), tests
(`test/protocols.py`, `test/protodec.py`, `test/test*.py`) or the protocol
catalogue.  It writes `programs/blind/<name>.setl` and `test/blind_<name>.py`
and changes nothing else.  The silicon is fixed: no RTL change is allowed.

## Judge

sigrok's own decoder for the protocol reads the pins the test recorded
(`test/run_blind.py`), and the test runs on the RTL with the golden model in
lockstep.  Every attempt is reported, including the ones that fail.


# Round 2

Committed **before** its draw (2026-12-20, 06:58 UTC), after round 1's six
protocols all passed ([RESULTS.md](RESULTS.md)).

## Pool

Round 1's pool without the six it drew: 49 decoders, in the same order.
Nothing was removed for being hard; a protocol that cannot be done is reported
as a failure, with the reason.

```
 0 ac97
 1 ade77xx
 2 adf435x
 3 adns5020
 4 amulet_ascii
 5 atsha204a
 6 avr_isp
 7 avr_pdi
 8 cc1101
 9 counter
10 dcf77
11 ds2408
12 ds243x
13 ds28ea00
14 edid
15 eeprom93xx
16 em4305
17 enc28j60
18 flexray
19 graycode
20 hdcp
21 iec
22 ir_rc6
23 jtag_ejtag
24 jtag_stm32
25 lm75
26 maple_bus
27 max7219
28 microwire
29 miller
30 mlx90614
31 morse
32 mrf24j40
33 mxc6225xu
34 nes_gamepad
35 nunchuk
36 pan1321
37 pca9571
38 sda2506
39 sdcard_sd
40 seven_segment
41 spdif
42 st7735
43 swim
44 t55xx
45 tca6408a
46 tdm_audio
47 tlc5620
48 x2444m
```

## Draw

drand mainnet, **round 6743991**, which did not exist when this section was
committed. The same rule as round 1 on this pool: index =
int(sha256(f"{rnd}:{k}"), 16) mod 49 for k = 0, 1, 2, ...; skip repeats;
the first **12** distinct indices are the trial. `python3 docs/blind/draw.py 2`.

## Authors and judge

As in round 1. Authors may now also read the documentation added after round 1
(the architecture's *Programming patterns and pitfalls*), so this round also
tests whether those additions help. Every attempt is reported.
