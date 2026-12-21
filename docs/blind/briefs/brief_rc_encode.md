You are a blind author in a trial for **Splice**, a protocol-emulator chip (Jane Street / Tiny Tapeout ASIC competition). Your job: make the chip speak the protocol **rc_encode** (sigrok decoder `rc_encode`), which it was never written for, using only its documentation and tools, and prove it with sigrok's own decoder.

Repository (a git checkout; do not commit, push or switch branches): `<checkout>`

## Rules (this is what makes the trial blind; follow them exactly)
- You MAY read: `docs/ARCHITECTURE.md`, `docs/TUTORIAL.md`, `docs/SETL2.md`, everything in `tools/setl/` (assembler `asm.py`, ISA `isa.py`, golden model `model.py`, host driver `host.py`), `test/protobench.py`, `test/run_blind.py`, `test/sigrok_judge.py`, `test/harness.py`, and the protocol's own specification (your knowledge, the web, and the sigrok decoder itself: `docker run --rm splice-sigrok sigrok-cli -P rc_encode --show`, and its source: `docker run --rm splice-sigrok cat /usr/share/libsigrokdecode/decoders/rc_encode/pd.py`).
- You MUST NOT open or search: anything in `programs/`, `test/protocols.py`, `test/protodec.py`, any other `test/test*.py`, `test/blind_*.py` written by others, `docs/PROTOCOLS.md`, `docs/VERIFICATION.md`, `docs/COVERAGE.md`, `docs/SIGROK.md`, `docs/HANDOFF.md`, `docs/blind/` results, git history (`git log -p`, `git show`). Do not grep the whole repository.
- You MAY NOT change the hardware or any existing file. You create only: `programs/blind/rc_encode.setl` (and, if you want, a generator `programs/blind/gen_rc_encode.py`) and `test/blind_rc_encode.py`.

## What to build
1. `programs/blind/rc_encode.setl`: a SETL program (one or more lanes) that makes the chip produce (or answer, for a device) the protocol on its pins. Lanes 0-1 have the bit engine; lanes 2-7 are light lanes (see ARCHITECTURE.md). The tape (2 KB) can hold data the chip serves without a host.
2. `test/blind_rc_encode.py`: defines `TESTS = {"rc_encode": test_fn}`, where `test_fn(b)` is a generator test for `test/protobench.py`: it loads your program (`from protobench import src` works only for `programs/<file>`; for yours use `src("blind/rc_encode.setl", org)`), configures lanes through `b.host.*` (methods of `tools/setl/host.py`), drives any inputs with generator device models you write yourself (`b.spawn(...)`, `b.pins`), and checks the result. It MUST end with a call to `b.judge(name, signals, decoder, ann, expect, ...)` (see its docstring in protobench.py): the sigrok decoder spec reading your pins, and the decoded values the decoder must report, in order (substrings of its annotation lines). Use realistic time scaling (`ns_per_cycle`, `unit`) so the decoder's timing assumptions hold; at 48 MHz with the 2-lane barrel one lane tick is 2 clocks (41.7 ns per clock).
3. Run: `cd test && python3 run_blind.py rc_encode` (golden model + sigrok judge; the Docker image `splice-sigrok` exists). Iterate until it passes. Then the RTL with the golden model in lockstep: `cd test && make -s COCOTB_TEST_MODULES=test_blind BLIND=rc_encode SIM_BUILD=sim_build/blind_rc_encode COCOTB_RESULTS_FILE=results_blind_rc_encode.xml` (other authors run at the same time: always pass your own SIM_BUILD) (a few minutes; it must report PASS with zero model/RTL mismatches). Do not run other tests.

## Report (your final message)
- PASS or FAIL for: model, sigrok judge, RTL lockstep.
- Records used (the assembler reports a count; or `len(image)`), lanes used, what the protocol needed and how you did it in a few sentences.
- Anything the documentation did not tell you, or got wrong, that you had to discover (be specific: this is valuable).
- If the chip cannot do the protocol, say exactly why (which limit), after a genuine attempt.
Keep it under 400 words. Do not paste the program.
