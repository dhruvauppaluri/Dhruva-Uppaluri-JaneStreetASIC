# The demo video

`docs/playground/splice-demo.mp4` (94 s) is generated, not edited: every waveform in it is
recorded from the golden model and decoded independently.

1. Record the pin traces into a work folder `W`:
   `cd test && python3 -c "import sigrok_judge as s; s.dump('W/vcd', ['usb_device','eight_at_once'])"`,
   then decode the USB trace with sigrok:
   `sigrok-cli -I vcd -i W/vcd/usb.vcd -P usb_signalling:dp=DP:dm=DM:signalling=full-speed,usb_packet,usb_request -A usb_packet=packet,usb_request --protocol-decoder-samplenum > W/vcd/usb_dec.txt`.
2. `python3 tools/video/capture.py <checkout's parent>` writes `eight.json` and `uart.json`
   (edit `S` in the script to point at `W`).
3. Put the layout render (`gds_render.png` from a GDS run, scaled to 6000 px) at
   `W/layout.jpg` and a screenshot of the playground at `W/playground.png`.
4. `python3 tools/video/build.py W W/splice-demo.mp4` (or `W preview` for one still per
   scene). Needs Pillow, ffmpeg and macOS's New York, Helvetica Neue and Menlo fonts.
