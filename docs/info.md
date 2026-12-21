## How it works

Splice is a protocol emulator with no CPU. A protocol is a **state graph** held in
on-chip SRAM, one 64-bit **record** per state. A record says what to do on entering the
state (drive or release pins, shift a bit, push or pop a byte, load a timer or counter,
read or write the tape), what to wait for (a timer, a pin level or edge, a FIFO, a
counter, a shift-register match, another lane's flag) and which of two states comes next.
A UART transmitter is 4 records; a CAN 2.0A transmitter with stuffing, CRC-15 and the ACK
slot is 89. Changing the protocol means loading a different graph: nothing in the silicon
knows any protocol.

* **Eight lanes** run eight graphs at once. They share the 512 × 64 record SRAM on a
  **barrel** of 2, 4 or 8 slots: lane *i* owns the clocks where the slot counter equals *i*,
  so every lane can change state on every one of its **ticks** (clk / slots / (DIV+1)) and
  no lane can stall another (proved formally).
* **Lanes 0-1 are full lanes**: each has a **bit engine**, a SERDES at the clock rate (NRZ,
  NRZI or Manchester, bit stuffing, a CRC of up to 32 bits, an NCO or an external clock,
  a receiver that resynchronises on every edge), an 8-deep TX FIFO and a 16-deep RX FIFO. **Lanes 2-7 are light lanes**
  with a 16-bit CRC/LFSR and 4-deep FIFOs; they run in the 4- and 8-slot modes.
* A shared 2 KB **tape** (a 512 × 32 SRAM) holds tables, register maps, descriptors and
  captures, so a lane can be a device with no host in the loop: a USB device that
  enumerates, a 1-Wire device in the ROM search, a SPI flash, an I²C EEPROM.
* **Links** move bytes from one lane's RX FIFO into another lane's TX FIFO, and lanes
  can read each other's flags, so protocols are bridged on chip (UART into I²C) with no
  host in the data path.
* A **pin router** maps each lane's output slots to `uo` and `uio` pins as push-pull,
  open-drain, tri-state or inverted.

102 example programs in 63 protocol families are in `programs/` (catalogue:
`docs/PROTOCOLS.md`), among them UART with auto-baud, SPI, I²C, 1-Wire, CAN, LIN, USB low
and full speed, 10BASE-T, JTAG, SWD, DMX512, MIDI, ARINC 429, MIL-STD-1553, HDMI-CEC,
USB Power Delivery, WS2812 and infrared. Full details: `docs/ARCHITECTURE.md`; the
assembler is `tools/setl/asm.py`.

## How to test

Connect an SPI host (the RP2350 on the demo board) to ui7 (SCK), ui6 (MOSI), ui5 (CS_n)
and uo7 (MISO): SPI mode 0, MSB first, SCK at most clk/16.

1. Read register 0x82: it returns 0x5E (ID). Register 0x83 returns 0x02 (version: Splice;
   the first generation returned 0x01), and register 0xC1 on page 2 (command byte `0x42`,
   then `0xC1`) returns 0x52.
2. Run the board self-test, which needs no external parts: copy `tools/setl/` and
   `examples/*.py` to the RP2350 (MicroPython), set the GPIO numbers in `board.py`, then
   `import selftest; selftest.main()`. It checks the ID, the lane registers, all 512
   record words, a FIFO, and an on-chip UART loopback from lane 0 to lane 1 at 9600,
   115200 and 1 M baud. `PYTHONPATH=tools python3 examples/selftest.py --model` runs the
   same test on the golden model on a PC.
3. To run a protocol by hand: `python -m setl.asm programs/uart_tx.setl -o uart.json`,
   then with `tools/setl/host.py`: `load_image`, `config_lane(0, start, ta=clk/(2*baud)-1,
   outmap=['uo0'])`, `run(1)`, `push(0, b"hello")`. uo0 sends UART at the chosen rate.

`docs/BRINGUP.md` has the full bring-up plan.

## External hardware

Pull-up resistors on the uio pins used for open-drain buses (I²C, 1-Wire) and whatever
devices a test talks to. A logic analyzer (sigrok/PulseView) is recommended. No other
hardware is required.
