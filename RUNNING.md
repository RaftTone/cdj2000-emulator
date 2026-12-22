# Running

Everything below assumes you have built both emulators (BUILD.md) and extracted
your own firmware into `firmware/` (FIRMWARE.md). Run every command from the
repository root.

For the CDJ-2000NXS, the quickest start is `python -m tools.cdj_main.launch
deck` (a generated test track, or `CDJ_USB=IMAGE` for your own USB image);
README.md describes its defaults and DEVELOPING.md the agent workflow. The
sections below are the original CDJ-2000 profile unless they say NXS.

## The whole player, in a window

```sh
python -m tools.cdj_main.view_vm
```

MAIN boots on QEMU, the GUI board boots on the Blackfin simulator, the two are
linked, and the GUI's framebuffer appears in a window with the player's controls
drawn around it.

The default device view fits the deck to the window, with the firmware LCD
kept separate from the controls. Resize freely, or use **Full screen** and
Escape. **Inspector** opens the unassigned digital/analogue inputs and control
channel tools; **Controls ?** explains the gestures. Ordinary mouse-down holds
a key until mouse-up (including outside its hit box) or deck focus loss.
Closing an attached viewer releases its owned contacts without clearing analog
settings. Shift-click is a long
press, Ctrl/right-click latches a key, and the browse knob accepts drag and
scroll without also sending a push. Arrow keys navigate the focused deck;
holding Enter or Space holds the originally focused control until key-up or
focus loss. Inspector and lab buttons also support mouse and keyboard holds;
auto-repeat does not enqueue additional presses. Releasing one input source
does not release another source or a right-click latch on the same key.
The UTILITY shortcut and mouse browse push remain timed gestures. Ordinary
holds bypass the serialized pulse queue; rapid clicks can still miss firmware
sampling, so hold a key deliberately when testing. Lights represent host input
feedback, not decoded hardware LEDs. The existing `--skin lab` viewer remains
available for bit-level work; `--scale` controls that view's integer zoom.

For the experimental NXS profile, use a new run directory:

```sh
python -m tools.cdj_main.nxs_vm runs/nxs-deck --ui --seconds 3600
```

The launcher owns both emulators; the deck attaches to their framebuffer and
input port. Closing the deck stops that run. This does not remove the NXS
profile's remaining DSP limitations or add jog rotation/audio.
To view an existing run without starting or stopping its emulators:

```sh
python -m tools.cdj_gui.view_ui --attach --device-name CDJ-2000NXS \
  --output runs/nxs-deck/screen.ppm --control-port 5984
```

An attached viewer can also display a saved frame; a static image alone is
not evidence that either emulator is running. After five seconds without a
framebuffer publication, the status bar reports its age and marks emulator
liveness unverified rather than retaining an old FPS value. This does not
mean the emulator is stopped: firmware may simply leave the picture unchanged.

**It takes half a minute to become interesting.** Measured with
`boot_vm --poll-every 5 --frames`: black until about 15 s, the Pioneer logo at
about 20 s, the rekordbox logo at 25 s, and the player screen showing `NO DISC`
-- the handshake with MAIN complete, the record stream running -- at about
35 s. MAIN's handshake words (`GuiCom mode`, the ready words) are set within
the first three seconds; the rest is MAIN's own boot sequence.

**And it may still not get there.** The GUI board's double fault at
`0x00b99196` is a link race (README, "Read this first"): a plain status record
lands on an announcement the firmware is mid-transaction on, halfword 30 reads
0 where it validated 112, and the checksum loop walks off the CPLB map. On the
wall-clock time base it hit four of six 90 s boots with the simulator's
defaults and none of three with `BFIN_LINK_ANNOUNCE_STICKY=1`, which the
launchers therefore set; pass `--gui-env BFIN_LINK_ANNOUNCE_STICKY=` to
`boot_vm` to switch it off for an A/B. The earlier note that the switch made no
difference was measured on the instruction-counted time base, where the race
was much less likely to be hit at all. The simulator writes the fault line to
its log:

```sh
tail "$TEMP/vm-ui-sim.log"      # or vm-gui.log for a headless run
```

A frozen panel with no fault line in the log is a different thing: that is the
firmware simply not having drawn anything new, which is normal for long
stretches.

Closing the window stops both boards. QEMU is asked to quit through its monitor
rather than killed, so its log is flushed instead of truncated.

### With a card

```sh
python -m tools.cdj_main.make_sd_image <contents-dir> runs/card.img --size 128M
python -m tools.cdj_main.view_vm --sd runs/card.img
```

`make_sd_image` builds a FAT32 image with an MBR partition where the firmware
expects one. Giving `--sd` also presses the `SD` source key by default, because
nothing else selects the medium.

If you pass a card image that does not exist, `view_vm` says so and stops. That
check exists because MAIN exits before the GUI ever reaches it, and the window
would otherwise show the boot screen for ever without saying why.

### A card with coloured cues (a rekordbox 6 / 7 export, synthetic)

```sh
python -m tools.cdj_main.cue_fixture --out runs/cards/cuefix        # three tracks, spec built in
python -m tools.cdj_main.cue_fixture --print-spec > tracks.json     # edit, then --spec tracks.json
python -m tools.cdj_main.view_vm --sd runs/cards/cuefix/card.img
python -m tools.cdj_main.anlz_cues runs/cards/cuefix/stick          # list every cue of every .DAT / .EXT
```

`rb_card` and `stick_card` need a rekordbox library or a real stick, and the library's analysis files hold no cues.
`cue_fixture` writes the whole export itself from a JSON spec, with no rekordbox, ffmpeg or third-party music (a track
with `"mp3": 320` needs ffmpeg; `"noise": 0.1` marks every sample), and the
same spec gives the same files byte for byte. Per track: a WAV whose kick, downbeat click and phrase tone sit on exact
samples; `export.pdb` (title, key, BPM, playlist; rb_card's PDB editing); and the `.DAT` / `.EXT` in the folder the
player computes from the path (`anlz_path.py`), with PQTZ (one entry per beat), PWAV, PWV2, PWV3 and the cue lists.
`summary.txt` lists every cue in seconds. The built-in spec has hot cues A to H (plain, coloured by RGB, a synthetic
code and RGB pair, a 4-beat and an 8-beat hot loop, comments), nine memory cues in colour ids 0 to 8, a memory loop
and a half-beat memory loop, one track without cues. Left out: PWV5 / PWV4 / PQT2 / `.2EX` (a deck falls back to the
blue waveform).

What a rekordbox export holds for cues (`tools/cdj_main/anlz_cues.py` has the byte layout):

| where | what |
| --- | --- |
| `.DAT`, two `PCOB` tags (hot list, then memory list), read by the CDJ-2000 | `PCPT` entries, 0x38 bytes: cue number (0 = memory), time and loop end in ms, point or loop. **No colour.** Hot cues A to C only |
| `.EXT`, the same two `PCOB` tags | hot cues D to H |
| `.EXT`, two `PCO2` tags (hot, memory), read by the 2000NXS2 and later | `PCP2` entries, 88 bytes plus the comment: a memory cue or loop's **colour id at +0x1C** (0 none, 1 to 8 = the rows Pink, Red, Orange, Yellow, Green, Aqua, Blue, Purple of `export.pdb`'s colour table), a quantised loop's length in beats, the comment, and for hot cues the **colour code and RGB** after the comment |
| `export.pdb` | the colour table rows 1 to 8 (rekordbox-pdb's base export has them); a memory cue's colour is not in the PDB |

Sources: Deep Symmetry's rekordbox export analysis (ANLZ "Cue List Tag" and "Extended (nxs2) Cue List Tag"), crate-digger's
`rekordbox_anlz.ksy` (`color_id`, `color_code`), beat-link's `CueList`. Checked byte for byte against the real rekordbox 6 / 7
exports in our fixture cards: the hot cue lists, the empty memory lists and every `PCP2` field (`tests/test_anlz_cues.py`
holds two real entries as vectors), and read back with pyrekordbox's independent parser (`tests/test_cue_fixture.py`).
**Not checked against a rekordbox export:** a non-empty rekordbox *memory* list (its header words and order links
follow the CDJ's own lists and the documentation), a memory *loop*'s status word, and which code goes with which RGB for
a palette colour (our one palette cue is synthetic). Run `anlz_cues` on a real stick with coloured memory cues to settle
these. The audio recipe, the spec and the bar and beat arithmetic follow FilHouston's test stick builder in Stijn
Jacobs' cdj-nxs2-qemu (`scripts/media/make_test_stick.py`), which goes through baken and ffmpeg instead.

### The buttons

The virtual buttons sit **beside** the picture, never on it. `BROWSE`,
`TAG LIST`, `INFO`, `MENU` across the top and `LINK`, `USB`, `SD`, `DISC` down
the left are backlit plastic on the real player and appear in no frame the
firmware draws -- so drawing them onto the panel would be inventing content.
See the README.

The window refuses to start unless it can reach every input the board decodes.
`view_ui --coverage` prints `48 of 48` and exits non-zero on a gap.

### Driving it from another shell

The window opens a control channel into the running machine, and it is not the
only thing that can talk to it:

```sh
python -m tools.cdj_main.panel_control --port 5984 press sd
python -m tools.cdj_main.panel_control --port 5984 rotary 4 +8
python -m tools.cdj_main.panel_control --port 5984 state
```

A press is a **pulse, not a state**: the firmware's handlers are rising-edge
detectors, so a bit held down for ever is the same as one never pressed. And a
press must be held long enough to land in a status record -- the plans use
2800 ms, and at the board's 300 ms default not one of 24 measured presses ever
arrived. `panel_control` refuses a press below the floor rather than sending one
that cannot be seen.

`--no-control` leaves the channel closed. That is what makes a run a control
run: nothing binds, nothing is merged into the panel payload, and the difference
between two runs is then attributable to the input rather than to the machinery.

## Headless, for a capture

```sh
python -m tools.cdj_main.boot_vm --seconds 150 --output runs/frame.png
```

Same two boards, no window, one frame at the end. It finishes by reading MAIN's
own words back through the QEMU monitor, so the report says what the machine
thought rather than what the picture suggests:

| word | address | means |
|---|---|---|
| panel state | `0x04fe29f4` | non-zero once a panel frame was accepted |
| GuiCom mode | `0x04c06fb0` | 1, 3 or 4 makes the send task serve the GUI |
| ready words | `0x0489bcf4` | both non-zero means the handshake completed |
| bAnsReceive | `0x0489b368` | toggles while answers are coming back |

Useful flags: `--frames DIR --frame-every 2` samples the screen on a fixed grid,
`--caution` decodes MAIN's error store, `--watch ADDR` reads memory as it runs,
and `--no-peer` switches off the canned MAIN answers so that what appears on
screen came from the machine rather than from a file.

## Faster, repeatable runs

```sh
CDJ_COSIM_FAST=1 python -m tools.cdj_main.boot_vm --cosim ...
```

`boot_vm --cosim`, and everything that starts it (`cosim_scenario`), takes this
switch. It is off by default. It sets three things, which can also be set alone:

| variable | does |
|---|---|
| `CDJ_COSIM_SHM`, `BFIN_COSIM_SHM` | (`boot_vm` picks the path) the two boards tell each other their time and pass their frames in shared memory; the socket only wakes a board that sleeps. What is said, and at what guest time, does not change. A simulator without patch 34 is noticed and served over the socket. |
| `CDJ_C6727_SYNC=1` | the real DSP core runs on MAIN's thread, a 100 us chunk at a time from the virtual clock, instead of on its own. It is then from 50 us behind to 50 us ahead of MAIN; on its thread it is up to 100 us behind, wherever the host puts it. `CDJ_C6727_SLACK_US` has nothing to do in this mode. Needs `-icount`. |
| `CDJ_USB_SYNC=1` | a read of the stick's image is waited for on the spot, as the SD card's model always does, instead of landing at the guest time the host's disk is done. `CDJ_USB_READ_BPS` works as before. A passed-through USB device is not affected. |

Without the last two, two runs of one input are not the same run: the DSP and
the stick answer when the host gets to it. With them the same input gives the
same log, interrupts, link traffic, audio and frames, byte for byte (checked
over 60 and 72 guest seconds with a track playing), as long as the input itself
comes at guest times (`CDJ_PANEL_KEYS`, `CDJ_MAIN_POKE_AT`), and up to where the
shorter run ends: a run is still stopped at a host time.
A key sent over the panel's socket arrives when the host sends it.

`CDJ_COSIM_SPIN_US` / `BFIN_COSIM_SPIN_US` (20, a guess: about what a sleep and
a wake-up cost) is how long a board looks for the other one's time before it
sleeps.

## Dense frames, for an animation

`--frames` samples the live frame on a wall-clock tick (2 s by default): enough for before and after, far too
few for a GIF.  The simulator can publish every frame it draws (patch 15), about 55 a second of guest time, which
is gigabytes for a minute.  `--dense-frames` arms that only inside a window of guest seconds, keeps
`--dense-fps` frames per guest second as PNG and deletes the rest as they arrive:

    python -m tools.cdj_main.cosim_scenario --card card.img --out runs/cosim/anim \
        --dense-window 28:40 --dense-fps 10

writes `runs/cosim/anim/dense/png/t<guest seconds>.png` and `dense.gif`, whose delays follow the guest stamps
(it plays at guest speed however long the emulator took).  A 12 s window at 10 a second is about 110 frames and
4 MB, from about 670 archived.  `boot_vm` takes the same as `--dense-frames DIR --dense-window FROM:TO
--dense-fps N --dense-gif FILE`; it needs `--cosim` (the guest clock is MAIN's link log) and a simulator with
patch 15 (`bin/cdj-run-frames`, or `bin/cdj-run` rebuilt from the current patch stack; `boot_vm` looks for the
sibling by itself).  The window starts a second early so the archive is already armed; the GIF is written when
the run ends, so stop it with SIGINT (`cosim_scenario` does), not a kill.

## A slower GUI core (SDRAM waits)

The simulated Blackfin runs an instruction a cycle, so the GUI task that keeps a playing deck's screen up needs
about 7 % of the core where the deck's own measurement says it is close to all of it: a lag that is the GUI
running out of time shows on the deck and never here.  Patch 18 adds a first-order model of the wait for memory,
off by default:

    python -m tools.cdj_main.cosim_scenario ... --gui-env BFIN_MEM_STALL=1

Loads, stores and fetches go through the CPLBs (cacheable or not) and a 16 KB I-cache and a 16 KB D-cache; a
miss costs `BFIN_STALL_FILL` cycles (default 90), an uncached SDRAM read `BFIN_STALL_RD` (45), an uncached or
write-through write `BFIN_STALL_WR` (12), a flash access `BFIN_STALL_ASYNC` (40), a core or system MMR
`BFIN_STALL_MMR` (0).  The `STATS mem` line of the GUI log (`BFIN_STATS` is on in `cosim_scenario`) counts hits,
misses and uncached accesses of both caches and the stall cycles; a write-through write counts as uncached, a flash
or MMR access is in the stall cycles only, and a fetch is counted once per 8 bytes.  Busy time of the core is
`1 - parked_s / guest_s` in the `STATS wall` line; a cost per published frame is
`(guest_s - parked_s) * 400e6 / published`.

The waits slow the core only on a time base that counts them, and `cosim_scenario` runs on the virtual one.  On the
default wall-clock base (`boot_vm`, `twoboard` and `nxs_vm` without `--cosim`) guest time follows the host: the
counters run, nothing slows, and the simulator says so when it starts.  Not modelled, besides the bus: dirty lines
going back on an eviction, and the guest's cache flush and invalidate instructions.

Measured on the stock GUI with a track playing (card-camp836, 30 s of play): off 7 % busy, 1.0 million cycles a
published frame; the defaults 19 %, 2.8 million; fill 200 / read 100 / write 30, 35 %, 5.4 million.  The deck's
12 million a frame is not reached by plausible SDRAM waits alone: the rest is something this model leaves out
(DMA taking the bus, the display's in the first place) or a cache that does not hold on the deck.  Set the
three numbers from a measurement on the deck, not from this table.

## What the glass shows while the GUI draws (scan-out)

The GUI board has no display controller: the PPI's DMA reads one frame buffer out of SDRAM, row after row, and
the panel shows the rows in the order they arrive.  On a deck that takes the whole frame period, about 65 us a row
at 60 Hz, so a firmware that writes into the buffer being scanned puts a frame on the glass that is half old and
half new.  The simulator's paced time bases send the rows of a frame back to back instead, at the end of the
period and just before the frame interrupt; every frame it publishes is the buffer at one instant, and that half
drawn frame never appears in a capture, however dense.

    python -m tools.cdj_main.cosim_scenario ... --gui-env BFIN_PPI_SCANOUT=1 --dense-fps 60

`BFIN_PPI_SCANOUT=1` (patch 19) sends each row at its own time in the frame (the period of `BFIN_PPI_FPS` over
the channel's Y_COUNT rows: 255 on this panel, 260 on the other revision), so the published frame is what the
panel scanned.  At the end of every frame it also reads the rows back from where they came from and logs a line
in the GUI log when the core wrote any of them after its scan:

    ppi scanout: frame 4711 torn, 37 rows (101..137) written after their scan, start 0x50db38, t81.204; 3 of 4711 frames torn

(every one of the first hundred, then one in a hundred).  Evidence that the pacing is on comes with it: the first three
frames and every six-hundredth log `ppi scanout: frame 2 scanned over 16.4 ms (255 rows, t1.234)`, the guest time from
row 0 to the last row (back to back it would read about 0 ms).  `BFIN_PPI_SCANOUT_TEAR=N` is a positive control for the
detector: once row N of a frame has gone out, the simulator flips a byte in the source of row 0, as a core writing
into the buffer being scanned would, so every frame must then be reported torn (1 row, 0..0).  A torn frame is the proof that the deck showed
something no instant of the buffer holds; none in a run means the firmware only draws into buffers the panel is
not scanning, and a glitch on the deck then has another cause.  It works on the wall clock and the virtual
base; `BFIN_PPI_DMA_DELAY` still wins when set.  The cost is an event per row, about 15,000 a second of guest
time, and one read of the frame per frame.  On the wall clock a row every 65 us is below the third of a
millisecond the run loop sleeps for, so the simulator spins instead of parking and keeps a host core busy (the
GUI board alone, 60 s: parked 26 s of 56 without it, 0 s of 49 with it); `cosim_scenario`'s virtual base jumps
from event to event and does not pay that.

Two other differences matter for a glitch that the deck shows and the emulator does not: the GUI core is faster
here (see "A slower GUI core" above; `BFIN_MEM_STALL=1` belongs with this), and `--dense-fps` below the
published rate (about 55 a second) drops frames, so a glitch one frame long is kept only with 60.

## A key held from the first second

`boot_vm --hold-key KEY[:SECONDS]` (also `cosim_scenario`) holds a panel key from guest time zero for SECONDS
(default 20), the way a person holds it while switching the deck on: `--hold-key delete:20` is the NEW FIRMWARE
mod's safe mode.  KEY is a name MAIN knows (`delete`, `memory`, `hot cue a`) or `BYTE.BIT`.  It writes a
`CDJ_PANEL_KEYS` entry `0:<byte>:<mask>:<seconds>`; the fourth field is the entry's own hold time (see
INPUT_MANIFEST.md).

## The GUI board on its own

The Blackfin board runs without MAIN if you feed it MAIN's side of the
conversation:

```sh
python -m tools.cdj_gui.main_packet packets/status.bin --mode 2 --player-mask 0xf
python -m tools.cdj_gui.view_ui --packet packets/status.bin
```

The `tools/cdj_gui/build_*` modules generate the rest of the stimulus: status
records, player state, browse lists, marker streams, waveform answers. This is
the fast path when you are working on the display and do not care what MAIN
thinks.

## Did that input change anything?

```sh
# 1. a control run of the same length with nothing pressed, into runs/control/
# 2. the mask of what moves by itself
python -m tools.cdj_main.frame_delta mask runs/control runs/anim-mask.bin --from 60
# 3. score the windows of the real run: <frames-dir> then SECONDS:NAME per input
python -m tools.cdj_main.frame_delta windows runs/frames 150:18.1 175:18.2     --mask runs/anim-mask.bin
```

A single pair, without any of that:

```sh
python -m tools.cdj_main.frame_delta pair runs/before.ppm runs/after.ppm
```

Comparing two frames straight is not enough: parts of the screen animate on
their own, and "the frame changed" is then not evidence of anything. The mask
comes from a control run of the same length with the same switches, and it says
which pixels move by themselves.

A mask from a different world erases exactly the fields that carry the evidence,
so a mask is only usable against the run it was made for.

## Accept or refuse an emulator build

`python -m tools.cdj_main.regress --out runs/regress/NAME` plays stock firmware through three runs of one deck, one after
the other, and prints one PASS / FAIL line per scenario; exit code 0 is all passed, 1 a failure, 2 something missing
or a port taken (PORT..PORT+5, for `link` also PORT+50..PORT+55). `CDJ_QEMU` and `CDJ_BFIN_SIM` pick the build. `--only link` is the two-deck run: two decks at once, so twice the load, and
not part of the default. Its key sequence has not passed yet: in its one run deck B browsed deck A's card over LINK but stopped one ENTER
short of the load; the sequence was corrected after that and not run again. The scenarios are in the tool's own help text.

It builds its own card (`cue_fixture`, synthetic, with noise in the tracks so that every stretch of the DAC tap names
its place in the track) and needs the firmware and ffmpeg. `results.json` keeps the SHA-256 of the QEMU binary and the
numbers behind the lines. On an Apple Silicon Mac the default takes 6 to 7 minutes.

On stock 4.33 (22.12.2026, three runs, two builds) all seven lines pass: the WAV bit for bit from sample 138 on (after the
load the DSP fades the first 3 ms in; after CUE it plays from sample 0), HOT CUE B from sample 705976 when it is called from
the card and from 705600, its exact place, at every later press, loop turns of 88200 samples with an 85-sample blend at the
seam, the MP3 95 dB from ffmpeg's decode. Two runs of one build are not the same run: the host sends the keys, so each
arrives up to a second of guest time earlier or later, and with it move the place of the pause and the length of each
stretch. What the firmware makes of a key did not differ.

Its limits: it says what the emulated deck does, not that a real one does the same. The firmware's own habits are written
into the checks (after a pause it goes on up to 13 CD frames further back, a loop may be a CD frame off four beats), so a line passes when the
emulator still does what it did, sample for sample where that is possible. Nothing here looks at the picture.

## Diagnostics

### NXS panel CPU error caused by DMA address modes

The NXS `E-7022: PANEL CPU ERROR` reproduced on 2026-09-09 was a MAIN
memory-initialization bug, not a missing panel identity byte. Startup uses
DMA with a fixed source word and an incrementing destination (`CHCR=0x4431`)
to clear RAM. The former generic DMA path incremented both addresses, reading
past the zero word and filling parts of RAM with unrelated data.

The UDP port table at `0x04687508` consequently contained `0xffff` ports.
Pro DJ Link endpoint creation returned `-41`; its receiver task then spun on
`-18` receive errors. That runnable priority-4 task starved the equally
prioritized panel receive task even though the panel interrupt had copied a
valid frame and woken it.

After respecting DMA source/destination modes, a stock NXS MAIN/GUI boot
with the unchanged zero panel payload produced a valid endpoint (`31` at
`0x04d10874`), zero UDP receive errors (`0x04d10e60`), and initialized panel
state (`1` at `0x051e2184`). The display no longer showed E-7022. That probe
still showed E-8709, but its serial wiring was incomplete: it exposed only
the request socket and sent the status serial channel to `null`. This was a
probe error, not evidence of a remaining communication failure in `nxs_vm`.
Another boot with no `CDJ_PANEL_FRAME` override confirmed the same state.
A live `analog 2 4660` command then appeared as `12 34` in both the received
frame (`0x04d1209c + 4`) and the validated payload (`0x051e218c + 4`).

Rebuild QEMU after updating the board source. The firmware-free regression
tests exercise the real board registers with the CPU stopped:

```sh
sh scripts/build-qemu-sh4.sh build/qemu
python -m pytest -q tests/test_main_dmac.py
```

The tests cover fixed, incrementing and decrementing addresses, 4- and
16-byte transfers, final register values, and copies crossing the DMA chunk
boundary. Set `CDJ_QEMU` if the binary lives outside `build/qemu/build/`.

### NXS E-8709 versus E-7010

The GUI's `BFIN_MAIN_LINK=host:port` bridge opens **two** TCP connections:
the request channel at `port` and the status channel at `port + 2`. It closes
both if either connection fails. QEMU therefore needs both `-serial`
backends; a listening request port alone is insufficient. `nxs_vm` already
sets these correctly. With its default port, they are 5980 and 5982;
5984 is the separate host panel-control port.

Verification on 2026-09-09 used the normal NXS launcher for 45 seconds,
without a proxy, firmware patches, or functional DSP overrides. The GUI
received 772,448 link bytes, displayed `Not Loaded.`, and reported
`E-7010: DSP DEVICE ERROR`, not E-8709. MAIN was running and communicating.

The tested QEMU binary's DSP interpreter stopped at PC `0xc004f306`, compact
instruction `0x2627`, with `parallel register write conflict`. Its captured
checkpoint was number 65, after 25,364,865 DSP packets. This identifies the
next execution blocker, not its architectural cause: decoding, packet
grouping, and delayed-result/loop timing still need to be distinguished.
The working tree's in-progress C674x changes were not rebuilt or altered by
this communication diagnosis, so this result describes the tested binary.

The later exploratory run `runs/nxs-interactive-exploratory-1` is not proof of
responsive controls: its GUI link byte count stopped at 9,032 by wall time
30 seconds and stayed there through 290 seconds. MAIN's input log nevertheless
records applied key down/up transitions from 139 seconds onward. Repeated UI
clicks also accumulated serialized 3.3-second pulses. Direct mouse contacts
fix that host gesture/queue problem, but do not establish that the firmware's
status delivery or display response is fixed. Native Tk gesture tests and the
compiled C input harness verify delivery to panel payloads, not firmware UI
response. The run ended because its viewer was closed.

A strict panel-delivery recheck on 2026-09-09 used the SPKERNEL-fixed binary
without functional DSP switches, with `CDJ_REQ_STATUS_FRESH=0` and
`CDJ_LINK_LINK_ROWS=off` to preserve request and answer bytes. A ten-second
`down 20 08` / `up 20 08` MENU contact opened the firmware's UTILITY screen.
Control snapshots showed frame counts 7,721, 9,986 and 12,258, the expected
held bit followed by released bits, and an empty pulse queue. GUI link bytes
grew from 492,432 at 40 seconds to 833,528 at 60 seconds. This establishes a
genuine panel-to-MAIN-to-GUI response, not complete boot: the visible E-7206
auth-chip banner and strict SPI1 DSP stop remain. Local temporary evidence is
in `/tmp/cdj-panel-delivery-strict-1`; it is not a committed test fixture.

The follow-up `/tmp/cdj-panel-delivery-visible-1` exercised the actual native
Tk deck against the rebuilt strict timed-SPI binary. A generated mouse-down
on MENU sent `down 20 08`; releasing outside the button sent `up 20 08`.
The control channel reported MENU held at frame 182, all bits released at
frame 221, and queue zero throughout. The captured firmware picture
`viewer-hold.png` visibly shows UTILITY, still with E-7206. DSP execution now
ended each phase by its cooperative budget rather than the earlier SPI fault.
This is visible-viewer interaction evidence, not an error-free boot gate or
evidence that USB/SD track loading is ready.

A later reproducible communication failure was traced to the GUI simulator's
SIC interrupt-mask write ordering, corrected by patch 07 (`69d0d88`). Rebuild
`bin/cdj-run` with `sh scripts/build-bfin-sim.sh build/gdb-17.2` to include it.
The fix prevents a duplicate interrupt from cancelling a newly armed payload
receive. A normal cached-transport boot with detailed tracing disabled now
passes a native Tk MENU hold/outside release, opens UTILITY, and retains free
MAIN message pools after 80 seconds. The focused native/input/transport suite
passes 128 tests. See `NXS_GUI_STALL.md` for the before/after trace and controls.
Do not enable fresh-only delivery as a workaround: it remains diagnostic-only.
E-7206 auth-chip emulation is still unresolved; USB/SD loading and audio playback
are not yet validated.

### NXS EMERGENCY LOOP at a track end (2026-10-06)

`EMERGENCY LOOP` on the player screen is status-record word 20 = 0x46, a
GUI message (`EMERGENCY LOOP(*)` in the GUI's message table). On a deck it
is the loop the player falls back to when its buffered audio runs out on a
stream it has not finished reading; MAIN's RS-232 `Emergency Loop Test`
command forces it by flagging the PCM region reader. The MAIN code that
raises 0x46 was not located. A normal track end does not show it, and the
stock firmware on the real C674x does not: on the confirmed USB, Obey (MP3)
played its last 28 s into track 06 with no message (`runs/el-real-5`,
`--functional-dsp-audio`, needle search while paused, then PLAY; also
`runs/el-real-3`).

It came from the DSP model (`--dsp-model`). For a coded stream MAIN's input
pump feeds 8 KiB file chunks beside each 0x28-frame header, one handshake
each (MAIN writes 0x118381c4 = 1, 2 for the file's last chunk; the DSP
clears it), and the stock DSP consumes the header only once it has decoded
its frames: 2.77 chunks per header for Obey (`runs/el-real-8`). The model
consumed every header on its first chunk, so its position ran 2.6x ahead of
MAIN's file reader; at the track's length most of the file was unread, MAIN
kept feeding the finished stream, showed EMERGENCY LOOP and started track 06
25-60 s late (`runs/el-model-1`). The model now keeps a coded header pending
until the chunks its frames take at the stream's mean rate (command +0x18
bytes over +0x1c frames) have arrived, caps the deck stream at its length as
the stock DSP does (its last-received word ends on length - 1), and treats
the 0x3000100/0x3000200 status write (MAIN's end-of-file flag) as a
status-block copy instead of frames. Obey now plays into track 06 with no
message and no gap (`runs/el-model-9`, `runs/el-model-final`). PCM
(AIFF/WAV, command 2) streams take their headers at once as before.

### Existing tracing tools

```sh
python -m tools.cdj_main.monitor "1,2,GU"      # MAIN's own service monitor
python -m tools.cdj_main.caution --live        # decode the caution store
python -m tools.cdj_main.gui_handshake         # measure the link handshake
python -m tools.cdj_gui.decode_link_dump run/main-link-dump.bin   # what MAIN's link handed the GUI
python -m tools.cdj_main.link_exchanges run/vm-main.log --dump run/main-link-dump.bin   # every request against MAIN's answers
```

`decode_link_dump` reads a `BFIN_MAIN_LINK_DUMP` (every record the simulator
handed the GUI firmware) and prints the status-word changes, every payload with
its list rows or player-state strings, and which announced payload lengths
were never delivered -- the shape of a frame the link lost.

`link_exchanges` reads MAIN's own log (`boot_vm --main-output`), pairs every
request the GUI sent (a delivered frame with bit 15 of word 1 set) with the
payloads MAIN sent before the next request, and prints a table per request
class -- type, cursor, words 3..5 -- of how often it was asked, how often a
payload answered it, which (length and command word), how fast, and how many
times the GUI asked again meanwhile; then the classes MAIN never answered
with a payload, and the frames delivered less than 0.5 ms after the one
before, which is the shape of a request the firmware read twice or not at
all. With `--dump` one payload of every answer signature is decoded from the
GUI's dump. On `trackload-45-final` it says, for instance, that the NXS
GUI's type-9 player-state request is answered by MAIN 4.33 with 224 bytes
under command `0x0009` (not the `0x19` layout the GUI tools build), that the
type-7 encoder-LED commands never get a payload, and that 93 of 8263 frames
went in back to back (see `CDJ_LINK_RX_GAP_US`).

`caution` turns MAIN's internal codes into the `E-nnnn` numbers the player would
show: `E-7010` is the audio DSP, `E-7020` the USB device, `E-7001` the disc
drive. One caution per priority survives, so killing the loudest one usually
reveals another that was pending all along.

### Task stacks at exit (`CDJ_REPORT=1`)

With `CDJ_REPORT=1` the MAIN board ends its log with one line per RTOS task:

```
cdj2000-main: stack tsk_DJcontInBufFile      base 0x048346c8 size  2048 used  1228 left   820 fill 70  StackCheckArea ok
```

The tasks come from the application's own task records in SDRAM (entry,
priority, stack size, stack base, name), found by scanning, so a modified
MAIN image is covered as the stock is. The RTOS fills each new stack with a
byte of its own (the task id); `used` is the high-water, from the top of the
stack down to the deepest word that lost the fill, and `left` what stayed
intact below it. `StackCheckArea ok` means the string the firmware's own
stack check compares is still at the bottom; a stack that had one and lost it
shows nothing there. `used - (no fill)` is a task that never started. The
high-water is what this run reached: the emulator answers every media request
at once and in one way, so a deck on a slow stick can go deeper.

## Speed

The GUI board's simulator interprets Blackfin instructions, and it used to
count guest time in instructions: every firmware delay, time-out and animation
stretched by however slow the interpreter was -- a factor of eleven, and a
five-minute boot. It now runs on the **wall clock** (`BFIN_TIME_BASE=wall`, the
default): guest ticks are delivered at `BFIN_CCLK_HZ` per second (400 MHz, the
clock the firmware programs its core timer for), and when the firmware parks
its main loop or executes `IDLE` the simulator sleeps until the next event or
the next record from MAIN. Guest time never runs ahead of the wall clock, so
this board and the QEMU board, which was always on the wall clock, see the same
time. (With `--dsp-thread`, the default, MAIN's waits for the interpreted
DSP on an HPI access are MAIN's own time, on the wall clock;
`nxs_vm --no-dsp-host-time` (`CDJ_NXS_DSP_HOST_TIME=0` in QEMU's
environment) stops MAIN's virtual clock for them instead, and `nxs_vm`
chooses that by itself with `--functional-dsp-audio`. See
PERFORMANCE.md, "Virtual time held while MAIN waits for the DSP" and "MAIN's
clock on host time again".) Bursts the interpreter cannot keep up with make guest time fall behind,
up to `BFIN_WALL_LAG_MS` (50); the excess is dropped and reported.

The display DMA is paced per frame at `BFIN_PPI_FPS` (60) instead of one
scanline per simulated cycle, and a receive with nothing to hand over retries
after `BFIN_SPORT_RETRY_US` (1000) of guest time. `--ppi-delay` on the
launchers still forces a per-line tick count for a run that needs the old
pacing.

Give the simulator `BFIN_STATS=<seconds>` and it prints a line per interval to
its log: instructions and MIPS, guest ticks, guest seconds against wall
seconds, time spent parked, dropped lag, frames scanned and published, bytes
from the link. `boot_vm --poll-every 5` prints MAIN's side on the same grid --
the handshake words, the RTOS tick counter and its rate, the CPU time of both
emulators -- and `--poll-output` keeps it as TSV.

A sampling profiler is built into the simulator for Windows, because gprof
on MinGW produces call counts but no samples: `BFIN_SAMPLE_PROFILE=<file>`
records the run thread's instruction pointer about a thousand times a second
(from `BFIN_SAMPLE_PROFILE_AT=<seconds>` on, if given), and `addr2line -f -e
bin/cdj-run.exe` resolves the addresses after rebasing them to `0x140000000`;
the first eight bytes of the file are the module base. This is what showed
that the GUI board sleeps through most of a boot and that the display
conversion, not the interpreter, was the largest consumer of the rest.

Two switches exist for reproducing a run rather than timing it:
`BFIN_TIME_BASE=insn` is the old instruction-counted time, and
`BFIN_EXIT_AFTER_TICKS=<n>` halts at a guest time, so two builds run to the
same tick count from the same packet file must produce the same picture and
the same instruction count. `BFIN_EXIT_AFTER_WALL=<seconds>` halts after a
wall time, which is what a `gprof` build needs to write its data.

Measured on an i7-13700H, GUI board alone (`run_headless --packet
packets/status.bin --seconds 60`):

| simulator | MIPS | guest ticks/s | wall clock to 1e9 ticks |
|---|---|---|---|
| as shipped before September 2026 | 8.4 | 41 M | 32.7 s |
| probes gated, page cache | 18.7 | 91 M | 10.9 s |
| + CPLB memo, no `getenv` on hot paths | 31.7 | 150 M | 6.6 s |
| + wall-clock time base | guest = wall, 400 M ticks/s | | |
| + display converted only on change | 2e9 ticks in 7.1 s (was 15.0 s), instruction-counted | | |
| + PLL lock event, MMU check without a call | 40 MIPS busy (was 28) on the same firmware timeline; 2.7 s off the top of every boot | | |
| + no `sprintf` per instruction | 45.7 ns per instruction busy (was 48), wall-clock run | | |

Two of those came out of the profiler after the time base was in. The first
`IDLE` of a boot -- the PLL programming sequence, `SIC_IWR`, `PLL_CTL`,
`PLL_DIV`, `IDLE` -- slept 2.68 s, because the PLL model had no lock event
and the only event pending that early was the simulator's own poll event; the
PLL now locks after `PLL_LOCKCNT` system clocks, and an `IDLE` whose wake-up
has already happened returns at once, as the chip does when `SIC_IWR` already
shows the source. The MMU check's memo hit still made two calls per access; a
window per table now answers an aligned, granted access inline. A deliberate
wait is no longer charged as lag either: an event further away than the lag
cap fires once, at its time, instead of being chased in 50 ms slices. The
full boot now shows the player screen at 28-34 s (was 34-36). The LZSS
accelerator was suspected for the same seconds and is innocent: with
`BFIN_FAST_LZSS_TRACE=1` all ten resource banks go through it natively
inside the first second of a boot, and the guest's own byte loop never
runs. The last per-instruction cost the profiler found was the
instruction text itself: every decoder formatted its immediate operands
with `sprintf` for a trace line nothing printed; that is gated now.

**NXS scope correction:** The media-state addresses and GUI routing functions
in the following historical section describe CDJ-2000. They are not verified
NXS addresses. NXS successfully lists TESTTONE.WAV with status halfword 26
still at `0x1000`; that value does not establish a mount or browse blocker.
Native NXS panel ENTER and LOAD are verified; see
NXS_LINK_LOADING.md for the actual captures and timing.

**Switching to a medium.** With a card image (`--sd card.img`, a rekordbox
export on it) the launchers put the card in at 10 s and press its key at
12 s, before the GUI's first browse, and the card's library -- the `SD`
header, the six categories, the card's folders and playlists -- is on the
screen together with the player screen, at 31-35 s, seven runs of seven.

Pressing the card's key on a running machine is a different path, and it
had two blockers. The first was ours: the board used to report the card
on the wrong media-state word. Status halfword 26 carries a 3-bit state
per source in MAIN's own order -- bits [11:9] LINK, [8:6] USB, [5:3] SD,
[2:0] DISC, built from the words at `0x0489bd68/6c/70/74` in that order --
and the GUI's key dispatcher (`0xb9b98c`) routes a SOURCE key on the state
of the source MAIN reports as current. The board held `0x0489bd6c` at 1,
which is the stick's word, so the SD key always found 0 and went to the
`Wait` platter (measured with the GUI's table watched: w4). Worse, holding
any of those words is harmful: with it MAIN answered the card's list
request with one-row records for 20 s (e2), without it the lists came at
once (e5, m3). The report is now opt-in (`CDJ_SD_MEDIA_STATE=1`,
`CDJ_SD_MOUNT_S`) and points at the SD word.

The second is the GUI's browse loop for the boot source, and it is a
command nibble. After the player screen the GUI browses the LINK source
(type 1, cursor 3, KIND 0) 30-40 times a second; MAIN, with no network
behind LINK, answers each poll with the one-row list `NO DISC` stamped as
command `0x11`, the answer to a cursor-*1* request. The GUI's consumer
(`0xb7eb48`) compares the command's low nibble with the cursor of the
request it has outstanding, flags the mismatch and re-sends -- for ever,
consuming every answer on the way (`BFIN_RECORD_TRACE`: 88 in 30 s). The
loop ended on its own only when the GUI was slowed down (three machines on
the host), and a link dump of such a run (e4) shows why: under load MAIN's
answers came stamped `0x13`. So the board now stamps the nibble of the
request being answered into MAIN's answer on the way out and re-stamps the
checksum (`CDJ_LINK_LINK_ROWS=match`, the default; `off` sends MAIN's
bytes untouched, `drop`/`empty` were tried and change nothing): the loop
is over by 40 s in six runs of six.

With both in place the SD key on a running machine brought the card's
library in 1.5-5.6 s in 3 runs of 9. In the others the key reached MAIN
(`0x04c084d8` goes to 1) but the GUI never saw halfword 18 change, because
MAIN's status records stopped flowing: 1-11 per 5 s against 200-400 in the
runs that worked. The GUI polls status in two shapes -- `0001 0000 ...`
when it opens a query and `0000 8000 ...` on every repeat -- and MAIN
answers the first at once and the second on its 3 s timer; once one answer
is late the GUI repeats and the rate collapses. `CDJ_REQ_STATUS_FRESH`
(on by default now) rewrites the repeat into the fresh shape, both words
(clearing bit 15 alone leaves an all-zero header, which MAIN answers by
re-sending its last browse answer). With it the key brings the library in
0.6-2.6 s in 6 runs of 8 (n1-n3, t1-t2, p1-p3). The two failures are the
open end: MAIN answering `0000 0000` polls -- the GUI fetching a payload
MAIN's record still announces -- with its last 48-byte browse answer, and
the card's list request with that same stale answer (n1 at 55.66 s).
Give a freshly inserted card ~25 s before pressing its key: MAIN's scan of
the card takes that long at 40 MIPS, and a key before it is done gets
one-row answers the GUI gives up on after ~5 s (m1).

Switching **away** from the card works: the USB key with no stick shows
the platter 1.5-3.5 s after the key, three of three.

**Loading a track.** The track list of a playlist is one 896-byte link
frame, and until 2026-09-03 both link models threw anything over 512 bytes
away -- the board without reporting the completion, which left MAIN's sender
dead for the rest of the run (`runs/nxs-swap/twoboard-10-load`: the answer
announced in 9 545 status records, never delivered). Both carry 4096 bytes
now, the protocol's own limit. What the browse keys of the NXS GUI do on this
MAIN is measured in `runs/nxs-swap/NOTE-trackload-2026-09-03.md`: the select
encoder (`rotary 7`) moves the left column, the pane follows, and no key was
found that sends the "enter" request. So the requests are injected instead:
`tools/cdj_main/link_inject.py` sits between the GUI (`BFIN_MAIN_LINK=
127.0.0.1:5990`) and MAIN and sends, at given seconds after the GUI connected,
an ENTER (`type 1 cursor 3, words 7 1 N` -- row N of MAIN's current list
becomes the list) or a LOAD (`type 7 cursor 1, words 0 N` -- the track at
index N of the current list). From the library screen, `--inject 90:1:3:7:1:0
--inject 110:1:3:7:1:0 --inject 130:1:3:7:1:0 --inject 155:7:1:0:0` opens
PLAYLIST, its first folder, that folder's first playlist -- the track list
draws -- and loads its first track: TRACK 01, overview waveform, and after a
second load the duration, BPM and key of the track (`trackload-12-load`,
frames t165-t250). MAIN's own console (`CDJ_DEBUG_CONSOLE=70`, the file
`TEMP/vm-console.txt`, Shift-JIS) narrates it: `BlackFin → ロード要求`,
`♪WAVE[0,400]`, `♪CUE(U/S)[3]`; arm it after the library is up, at 5 s it
broke the card switch.

The proxy can also edit what MAIN sends. The NXS MAIN fills status record
words 1 and 2 with the beat display's bitfields, MAIN 4.33 sends them as 0
(its builder starts at word 3 -- Ghidra on both, and on the NXS GUI, whose
decoder 0x00d0e346 splits them into the beat in the bar (bits 14..12 and
10..8), a source mode (bits 7..4), a state (3..0) and two 9-bit bars.beat
counters, 0x1ff = blank, that the screen-0 orchestrator 0x00d2d80c hands
the widgets 0x26, 0x40, 0xc1/0x83 and 0x105/0x10b/0x111). `--nxs-prefix
beat[:MODE[:STATE[:C1[:C2]]]][@SECONDS]` writes them into every record,
the beat computed from the record's own time and BPM, checksum redone;
`--status-word IDX=VALUE[/MASK][@SECONDS]` patches any other halfword. Both
go through `twoboard --proxy-arg=...`. trackload-89/90: the words reach the
GUI (the dump shows them) and nothing on the screen changes, in any of five
variants of mode, state and counters. trackload-91 probed three other record words as the layout switch: word 18 bits 5..3 = 4 changed nothing, word 19 bit 14 blanked the overview waveform, word 13 = 2 (the decoder's link-player path) froze the time display and corrupted the frame -- none opened the beat layout. The widgets those
setters address are not in the screen the GUI shows after a load (the
GUI's own screen registry calls it screen 0, `performance`: list on top,
deck strip below).
The simulator's call watch (`BFIN_CALL_WATCH=<pc>,...`, trackload-92/93)
showed the orchestrator 0x00d2d80c never running there: its event 0x10016
reaches screen 0's own dispatcher 0x00d3a97c, and the beat setters belong
to screen 5 (`browser` in the registry, 306 widgets, dispatcher
0x00d45456). The switch is the panel's BROWSE key (20.0, MAIN's own name
table): trackload-94 pressed it at 200 s and the GUI went to the full
performance screen -- title bar, detail waveform with ZOOM/GRID, and the
two-row MASTER/PLAYER phase meter with the beat countdowns, which drew the
proxy's fields: beat lit from the record's time and BPM, `08.1 Bars` and
`04.2 Bars` from the counters 0x21 and 0x12. So with

```
python -m tools.cdj_main.twoboard NAME --card CARD --keys keys.txt \
    --env CDJ_DSP_ACK=1 --env CDJ_DSP_POSITION=1 \
    --proxy-arg=--nxs-prefix=beat:1:0:0x21:0x12
```

and a keys file with `200 press 20.0` (BROWSE) before `230 press 16.0`
(PLAY), MAIN 4.33 plus the proxy drive every visible element of the NXS
phase meter.  There is no finer phase than the beat in that record: the
meter's lit segment is the beat in the bar (word 1 bits 14..12), the
countdowns are the two bars.beat counters, and the GUI has no field for the
position within the beat -- when the proxy also sends a beat grid
(`--nxs-markers beat:BPM`), it aligns the beat it announces to that grid.

The beat grid and the cue markers on the waveform are two more payloads the
NXS MAIN sends and MAIN 4.33 does not: command 0x20, the detail waveform
(PWV3 entries of the track's ANLZ file, one byte a column at 150 a second),
and command 0x21, four-byte marker records (type, then the time in
milliseconds as bytes 1, 3, 2), both in 448-halfword parts with the part
number in words 1/2 and the total in words 3/4 (NXS producers 0xa425bd60
and 0xa425c3b8; the GUI's first-frame decoder 0x00d0fa64 and wire handler
0x00d0fe00 stage them, the completion dispatch 0x00d0f1a8 hands them to
the consumers 0x00d2f51c and 0x00d2c118).  The GUI asks for them with
request types 0x20 and 0x21 when the status record's word 18 carries bit
11 (detail waveform) or bit 15 (markers) -- MAIN 4.33 reads a type-0x20
request as a cancel ("ｷｬﾝｾﾙできない") and answers with its last list.
`--nxs-waveform FILE` and `--nxs-markers beat:BPM[:OFFSET[:TYPE[:BAR]]],
cue:MS:TYPE,...` make the proxy answer those requests: the announcing
status record and the part go out together, MAIN's own announcements are
hidden while a transfer runs, every second typed request goes to MAIN to
pace the GUI, and MAIN's answers to those pass through (held back and
dropped, the GUI never completes the command, trackload-119; released in
a burst afterwards, the time display froze, trackload-106).  The
simulator's per-length frame slot must be deep enough to hold the parts
(`--gui-env BFIN_LINK_DEPTH=64`; with the default depth of 1 the firmware
saw every third part, trackload-103/105).  Drawing the detail waveform is
gated on the record as well (0x00d2f418): word 18 bits 5..3, the source,
must be neither 0 nor 4, and MAIN 4.33 sends 0 -- `--status-word
18=0x08/0x38` supplies a 1.
trackload-120/121: with the answers passing, the GUI takes all 34
detail-waveform parts and both marker parts and runs the consumers
0x00d2f51c (0x73c3 bytes) and 0x00d2c118 (0x674 bytes = 413 records)
once each -- and still drew nothing, because the draw gate 0x00d2f418
(called from the GUI task's loop 0x00cfd378) waits for a readiness word
(0x00cd3694) that the widget handler 0x00d2e8e8 sets on the
"detail waveform complete" message only if the first part's words 5/6
repeat the track length of the status record's words 7/8 (minutes,
seconds, frames within 2).  The proxy now copies those words in by
default, and trackload-122 draws it all: the detail waveform with the
beat grid's ticks scrolling under the play head, the cue point's marker
on it, the memory-cue triangles on the overview (`result-overview.png`).

The DSP model's transport, from MAIN's writes into the window
(`CDJ_DSP_TRACE`, trackload-96..118) and the DSP task that makes them
(0x19fca2, Ghidra; it resolves the window as `0xac0c....`): the tempo
slider is panel fields 2/3 and lands in +0x7bc0 as the playback rate,
fixed point with 2^20 = 1.0 (0x0010020c = +0.05 %); +0x7ba0 is a state
request (3 at PLAY, 2 at a pause, 4 for cue standby after a cue return and
at the load's end, 5 at an unload; the task follows the DSP's answer in
+0x7bf8); +0x7c80 = 0x11 / 0x21 is a locate to the position in +0x7c84
(stand there / run from there -- a CUE while playing sends 0x11, state 4,
0x21; the PLAY after it state 2 and 0x21); +0x7c9c = slot * 16 + command
with parameters in +0x7ca0..+0x7cac is the segment-slot interface: 0xc
flushes the slot (before a cue return and before IN), 1 is loop IN and 2
loop OUT with the point in +0x7ca8 as half frames (150 a second, the
position reader's unit) plus +0x7ca4 in samples -- MAIN quantises them to
the beat (7.805 s and 11.708 s = 16 and 24 beats at 123 BPM in
trackload-120/121, identical in both runs) and the DSP plays the segment;
+0x7bc4 is the flag word the task
rebuilds every pass from the deck's flag bytes (bit 31 = byte 0x690 in
state 4), not a transport command.  With `CDJ_DSP_POSITION=1` the model
follows the rate, the state requests, the locates and loops between the
two points.
trackload-120/121 (PLAY 230, pause 240, PLAY 247, CUE 255, PLAY 260, IN 268, OUT 272): the position stands at 9.6 s through the pause, resumes, returns to 0 and waits in standby, runs from the PLAY, and after IN/OUT loops between 7.805 s and 11.708 s; the NXS GUI's REMAIN follows all of it (result-overview.png).  Still open: the jog (panel field 6 plus the JOG TOUCH key 15.5
changed neither the rate nor any command in trackload-96/98/102 -- the
platter's pulses are not what that field carries), RELOOP/EXIT (not
pressed yet), and the flag bytes behind +0x7bc4.

The DSP itself is not a Pioneer custom part: `D710E001BZDHA275` is a TI
Aureus DA710 with a TMS320C67x+ core (UHPI host port, McASP audio, EMIF
SDRAM, a 768 KB internal ROM whose content is not public).  The program
MAIN downloads at boot -- `main-unpacked.bin` 0x1010 (54192 bytes) and
0xe3d0 (nine 32 KB pages and one of 24384) -- disassembles cleanly as
little-endian C67x+ at load address 0x10000000 with the pip package
`tms320c6x-disassembler`; the bytes and the listing are in
`runs/nxs-swap/dsp/`.  A full virtualisation would need a C67x+
interpreter plus the DA710 peripherals and the ROM; the listing's value
now is the host-window protocol it implements (its header dispatcher at
0x1004e1d8 tests the 0x03000100.. codes MAIN writes into +0x8140).

Two tool limits met on the way: gdb write watchpoints on the DSP window
(`--trace w:0xac0c7c9c:4`, the uncached alias MAIN uses -- the physical
0x0c0c.... never fires) slow MAIN to a fifth once the streaming loop
touches the window (trackload-118), and `BFIN_PEEK_WATCH` on a byte
address double-faults the NXS GUI at boot (trackload-115/116).

The 2000 MAIN's patch list for the beat part is the NXS MAIN's set of
status-source producers (the functions that feed its status builder
0xa425ca0c); the proxy is the stand-in until it exists.

The load itself is a handshake with the audio DSP, and the built-in DSP
model answers it only with `CDJ_DSP_ACK=1` (off by default; see the comments
in `emulator/qemu/cdj2000_dsp_model.c` for every word and the run that
measured it). With it MAIN writes the load's parameters, the stream format
and header into the DSP window, reads the file from the card and streams it
into the DSP over DMAC channel 5 -- the whole track, the way the player loads
into the DSP's 32 MB of SDRAM -- and reports the load complete when the last
buffer is in: `Musicﾛｰﾄﾞ要求完了通知受理 PL→全`, NOW LOADING ends, the
tempo field shows the track's BPM (`trackload-36-levels`, ~130 s of guest
time for a 3:17 WAV). Without the switch the load stays pending behind NOW
LOADING, or stops with `E-8302` once the model answers some words but not
others. `CDJ_DSP_TRACE=1` prints every acknowledged request with its
parameters, a per-second census of the control block's changed words and the
two buffer levels. The recipe that held (trackload-49..52, four of four): the
card given at launch (`--sd`), the SD SOURCE key at 60 s (`--source-key sd
--source-key-at 60` -- the card alone leaves the NXS GUI browsing LINK, and
its cursor-3 polls then collide with the injected ENTERs, trackload-47/48),
ENTERs at 90/110/130 and the LOAD at 155 s of the injector's clock; the
receive gap (`CDJ_LINK_RX_GAP_US`) is what made it hold. That recipe is a
tool:

```
python -m tools.cdj_main.twoboard trackload-60 --card runs/nxs-swap/rbstick1g.img
python -m tools.cdj_main.twoboard play-1 --card CARD --keys keys.txt --env CDJ_DSP_ACK=1 \
    --bootvm-arg=--trace=0x41bd304 --dry-run
```

`twoboard` starts MAIN (`boot_vm`, the card's work copy at launch, the SD key
at 60 s), the injecting proxy (`link_inject`, the four requests above unless
`--inject` or `--no-inject` says otherwise) and the GUI (`run_headless`),
presses panel keys from a `SECONDS ARGS` file through `panel_control`, and
leaves logs, frames, request dump, MAIN console and a README with every
command line in a fresh directory under `runs/nxs-swap/` -- an existing one is
refused, so runs never overwrite each other. `--env` is MAIN board environment
(`CDJ_*`), `--gui-env` the simulator's, `--bootvm-arg` anything else for
`boot_vm`; the gdb stub stays free for `--trace` because nothing is polled
unless `--poll-words` asks. Still blank: the time fields of the status record (words
5..8 read `0xbbbb` while a track is loaded, 0 once it is unloaded). The slot
table at window+0x7ce0 can now carry a state and an advancing position
(`CDJ_DSP_SLOT_REPORT`, trackload-59), but MAIN's player task reads it only
on its own command path (the copy at 0x1b39cc), which a PLAY in the
emulator does not take. Where the time really comes from was traced with
write watchpoints (`boot_vm --trace w:ADDR[:LEN]`, trackload-61..66): the
status record's word 5 is written at 0x216a24 -- 0xbbbb when 0x2cd378()
returns -1 -- and 0x2cd378 reads the deck's position word 0x4832214, which
only the stream worker's position function (0x1a8e60.., writers 0x1a8f00 and
0x1a979c, reading the DSP's per-buffer status at +0x81a0 and the fill
levels) ever sets. That function never runs in the emulator: the worker
stays in its load state waiting for the DSP, and neither consumption alone
(`CDJ_DSP_CONSUME`, trackload-67) nor a class-0 event (trackload-69) wakes
it into playback. The chain is known to its root: the position word is
written by the decoder task's state-3/4 handler, which only the stream
worker's state-1 handler commands, which only two player paths request --
the second load variant (taken when the deck's word X+416 is 1 at load
time) and the play handler when X+408 is 6. The emulator's load leaves
X+416 at 0 and PLAY sets X+408 to 4, so neither path runs (trackload-74..76;
X+416 = 1 turns out to be needle search, trackload-78).

That chain was the wrong one. Ghidra on the reader that writes the deck's
time words (trackload-84..88) says: X+620 (`0x4832214`) is the track LENGTH
in CD frames (-1 = unknown, which blanks the time display), and the elapsed
position is read from the DSP by 0x19e568, a function the tick 0x286248
calls every 10 ms: it takes the report block at window +0x7bf0..+0x7c60 --
+0x7bf0 status (0 = valid), +0x7bf4 low 16 bits = sample offset inside the
current frame (0..587, /294 = half frame), +0x7c10 = position in CD frames
(75 a second), +0x7c14 = the id of the load-queue record being played
(MAIN looks it up in the ring at 0x4836908 and takes the track length from
it) -- and writes X+0x224/0x226/0x228 (minutes, seconds, frames) and
X+0x218 (frames * 2 + half). The status record carries those as the time;
0x2cd378 only supplies the length for REMAIN and the end warning. So the
poke of trackload-83 drove the length, and the GUI's REMAIN display showed
length minus zero. The DSP model keeps that block with

```
CDJ_DSP_POSITION=1
```

taking the record id from the PCM-channel command +0x8100 = 2 (+0x8120),
starting the position at 0 with the load's closing +0x7ba0 = 4 and running
it from +0x7ba0 = 3 (PLAY) in real time. trackload-88, no poke: the deck's
length word becomes the record's 0x39e2 (3:17) at the load, the time words
count from PLAY, the GUI's REMAIN display TRACK 01 bleibt, X+620 = 0x39e2 (3:17) ab 170 s aus Datensatz 1, X+0x224 zählt ab PLAY; REMAIN 03:17 bei 230 s, 03:08 bei 240, 02:43 bei 265, 02:14 bei 295 (Echtzeit), Cursor wandert, kein Fehler (`result-overview.png`) and the waveform
cursor moves. Pitch, jog, cue and loop are not in the model's position yet
(it only runs, at nominal speed), and beat grid and phase meter are the next
things to trace from the GUI side. There is no audio path.

**Both boards in one guest time (co-simulation).** The GUI simulator runs about
thirty million instructions a second where the BF531 runs four hundred, and on the
wall clock that speed was part of the protocol: MAIN allows the GUI 3 ms per answer,
falls back to forced sends when it is late and resets it after ~7 s (E-8709). With
`--cosim` each board keeps guest time of its own -- MAIN under `-icount`, the GUI on
`BFIN_TIME_BASE=virtual` -- and `emulator/qemu/cdj2000_cosim.c` keeps them together
over one connection on PORT+5 with a 100 us link latency, so the GUI answers in its
own time as on the chip, however long the host takes. Both skip idle time; a run goes
at 0.4-0.7x real time.

```
python -m tools.cdj_main.boot_vm --cosim --sd CARD ...          # stock pair
python -m tools.cdj_main.nxs_vm RUN --cosim ...                 # NXS GUI, cdj2000-main
python -m tools.cdj_main.cosim_scenario --card CARD --playlist-row 4 --out runs/cosim/NAME [--show]
python -m tools.cdj_main.cosim_scenario --card CARD --out runs/cosim/NAME --manual --show
```

`cosim_scenario` is the track-load self-test: it boots the stock pair on its own
ports (6480.. by default; it refuses busy ones), presses its way from the SD library
to a playlist's track, loads it and presses PLAY, each step waiting for the event it
causes, and checks that MAIN's status records carry a running time (words 5..8). It
writes a table (`REPORT.md`), a frame per step and the logs. 2026-09-23, stock MAIN
4.33 + GUI 4.20, an MP3 from a rekordbox stick: library 13 s, playlist 16 s, track
list 22 s, LOAD 26 s, load closed 74 s, PLAY 76 s, REMAIN counting 04:52 -> 04:41 by
88 s of guest time (`runs/cosim/scenario-9`). `--manual --show` starts the same
machine with the deck window and presses nothing.

**SH-4 at deck speed.** Under `--cosim` MAIN's guest time is its instruction
count: `-icount shift=2` makes every instruction 4 ns, 250 million a guest
second, whatever the instruction. `CDJ_ICOUNT_MIPS=N` in QEMU's environment
(`patches/qemu-icount-mips.patch`) makes it N million a guest second instead,
any N, not only 1000 / 2^shift. Every device keeps its own timing in ns (TMU,
USB and SD rates, the LINK, the DSP, the GUI link), so code that needs more
instructions than the deck has meets its deadlines late, as on the deck:

```
CDJ_ICOUNT_MIPS=216 python -m tools.cdj_main.boot_vm --cosim ...   # nominal deck
CDJ_ICOUNT_MIPS=162 python -m tools.cdj_main.boot_vm --cosim ...   # slow end: budget checks
```

The calibration, and why it is a range:

| | value | from |
|---|---|---|
| CPU | SH7764, SH-4A core, at most 324 MHz (583 Dhrystone MIPS), 32 KB instruction + 32 KB operand cache, 108 MHz SDRAM bus | Renesas' SH7764 announcement (2007) |
| peripheral clock | 54 MHz: TMU0's 1 ms tick is TCOR 0x34bb + 1 at P-phi/4 | the firmware, `cdj2000_main.c` |
| core clock | 324 MHz: both clock modes the chip has give CPU : SuperHyway : bus : peripheral = 6 : 2 : 2 : 1, so a 54 MHz P-phi leaves no other value | SH7764 hardware manual (R01UH0360JJ0300), table 10.2 |
| caches | on, copy-back: the application invalidates both (CCR 0x808 at 0x04000818) and turns them on (CCR 0x105 at 0x0400086a); code and the kernel heap (0x05792270..) are in cached P0. About one SDRAM pointer literal in ten is a P2 (uncached) address | the firmware |
| cycles per instruction | 1.0 at best (dual issue, cache-resident code: the Dhrystone figure), 2.0 at worst (misses to the 108 MHz SDRAM, multiply and load latencies) | estimate |
| **deck rate** | **162 .. 324 M instructions a second, nominal 216** (1.5 cycles an instruction) | 324 MHz / 2.0 .. 1.0 |
| against the emulator's 250 | 0.77 .. 1.54 x slower, nominal 1.16 x | |

So the default 250 lies inside the range: a CPU budget measured at 250 is
optimistic by up to 1.54 x, not by 1.5 .. 2.5 x (that figure assumed a 200 MHz
core). 162 is the setting for a go / no-go check of a CPU-heavy feature. The
model is one cost for every instruction: no cycle counts per instruction class,
and no waits for memory unless `CDJ_MAIN_MEM=1` adds them (next paragraph). A
real measurement on a deck (an idle count over a known stretch) would replace
the range with a number.

**Memory waits.** `CDJ_MAIN_MEM=1` (`patches/qemu-sh4-mem-timing.patch`, needs
`--cosim`) charges MAIN for what leaves the CPU core: misses of the two 32 KB
caches (4-way, 32-byte lines, copy-back), uncached P2 accesses, the DSP's
window, the flash and the on-chip registers, all but the last on one external
bus. Set the instruction rate to cache-resident code then, not to the 162 ..
216 above, which already contain an average miss:

```
CDJ_ICOUNT_MIPS=324 CDJ_MAIN_MEM=1 python -m tools.cdj_main.boot_vm --cosim ...
CDJ_ICOUNT_MIPS=324 CDJ_MAIN_MEM_LOG=mem.txt python -m tools.cdj_main.boot_vm --cosim ...   # count only
```

| access | waits, in 108 MHz bus cycles | from |
|---|---|---|
| to the bus and back | 4 + 2 | guess: the manual names the stages, not their length |
| SDRAM read (a cache miss or a P2 load) | 5 to the first quadword (CL 3), 11 on the bus; another row of the bank 6 more | STR 0x00b80107 and MIM 0x03070241 as the reset code writes them; a single access is a 32-byte burst too (manual 11.7) |
| SDRAM write, store miss, `pref` | none until the bus is taken: 8 a burst, 11 a line read | the same |
| DSP window (CS3), 32 bits | read 17, 23 on the bus | CS3WCR 0x0240400a, CS3BCR 0x42424300; no wait for the DSP's RDY |
| flash (CS0), 16 bits | 11, 12 on the bus | CS0WCR 0x01000209 |
| on-chip register read | 8 | guess for all: the USB module's figure at 108 MHz (manual 21.3.2) |

`CDJ_MAIN_MEM_LOG=FILE` writes one block a guest second: `T` with the guest
time and, per class, the accesses and their waits in ns, then a line
`S STACK TIME WAITS` in ns for each 256 bytes of stack that was running, which
gives the load of each task. Without `CDJ_MAIN_MEM=1` it charges nothing, and
its times are what the waits would have made of them. Not in the model: DMA
taking the bus from the CPU (`CDJ_MAIN_STALL` holds MAIN outright), SDRAM
refresh, instruction pairing and load latencies, CCR (the caches count as on
from reset). The waits come out of the instruction budget like code does, so
runs repeat as well as they do without it: MAIN alone to the instruction, the
two boards, whose co-simulation is not that exact, to 0.01 % of load.
`tests/test_qemu_sh4_mem_timing.py` checks each class.

Stock 4.33, 324 M/s, WAV from USB (2026-12-22): MAIN's load, idle told by its
stack, is 4.9 % without and 15.0 % with the waits when a track is loaded, 5.5
and 16.6 % in play, 5.7 and 17.6 % browsing in play. Two thirds of the busy time
is waits, half of those instruction-cache misses, so the code that does the work
runs at about 106 M instructions a second, below the 162 above. Without the
guessed 6 cycles the 16.6 % would be 10.5 %, with 12 it would be 23 %. No deck has
confirmed it: the 333 status records a second a deck shows come out either way.
The idle task polls uncached memory, so it turns about six times slower. A run
costs QEMU about 1.2 times the CPU time a guest second, counting only 2 times.

**CPU load.** MAIN's idle task spins (on 4.33 in 0x04306100..0x04306aff), so
the load is the share of instructions outside it, at any rate. The
`rangecount` plugin (DEVELOPING.md) with `lo=0x04306100,hi=0x04306b00` and a
`mark` that the work under test passes prints `COUNT ALL` at every pass;
between two such lines `1 - dCOUNT/dALL` is the load. A profiler that turns
instructions into ms at 250 M a second has to use N instead.

**Sound: the PCM tap.** `cosim_scenario --audio` records what MAIN streams into
the DSP (`CDJ_DSP_STREAM_DUMP`) and where the position model says the deck is
(`CDJ_DSP_TRANSPORT_LOG`, every 10 ms of guest time while it plays), and
`tools/cdj_main/deck_audio.py` renders the two into `deck.wav`. For an MP3 the stream
is the file's audio data itself: 8192-byte blocks in the two halves of the staging
area (+0x81e0 / +0xbea0), each followed by a 24-byte tail (`0, 1, 0, 8, 0, 0` as u32),
block n of record 1 = file offset 0x9a000 + 8192 n, the first block zeros. Joined per
record and decoded with ffmpeg, then played by the transport log -- silence while the
deck stands, jumps at CUE and loops, the tempo word as the rate. Measured 2026-09-23
(`runs/cosim/audio-2`): 20 s after PLAY, correlation 1.0000 with the original file
over 15 s, 22.7 ms in (the zero first block). This is not the DSP: no master tempo,
EQ or effects.

A WAV track's stream takes `deck_audio --pcm 16` (or `24`; `cosim_scenario --audio` does
not pass it, so a WAV comes out silent there): blocks of 2352 frames (9408 or 14112 bytes) in
the same two halves, each followed by a 64-byte tail (+0xbde0 / +0xfaa0) whose first word
is where the block starts in the file, in units of 588 frames (1/75 s, a quarter of a block).
Measured 2026-10-30, stock MAIN 4.33 on the DSP model, 16 bit 44.1 kHz: 30 blocks at the
load with words 0, 4, 8.., 30 at PLAY with words 1, 5, 9.., and then no more, with or without
`CDJ_DSP_CONSUME`. So the render held the track's first 1.6 s, byte for byte the file's, and
nothing after them. That was the model's level accounting, not MAIN (2026-11-22): a card
with the track's ANLZ files made MAIN keep a ring of 25 to 30 s in the DSP and read on as
the ring empties, and the model booked 40 level units a block instead of 4 and played nothing
out. A PCM block is now 4 CD frames (16, 24 and 32 bit alike, as the C6727 core books them),
the deck plays 75 a second out of `+0x7cd0` into `+0x7ccc`, and the stream goes on as with
the real core: a start fill of about 5.5 MB, then 100 blocks every 5.3 s of play
(`CDJ_READ_LOG=1`). `CDJ_DSP_PCM_LEVELS=0` brings the old accounting back for an A/B. A card
without ANLZ files was never limited (MAIN pushes the whole file in 3.5 s); an MP3 still
books 40 units per 9408 bytes and plays nothing out, so it stops after about 90 blocks.

`gui_update_check` is the gate for a GUI update file, the GUI board's counterpart of
`safety_check`: in one guest time, stock MAIN 4.33 in the update key mode installs
`--upd FILE` on the stock GUI 4.20 over the link, then the GUI running the new body,
started from the flash that install left, takes the stock `C2KGUI.UPD` back. Each time
the flash is dumped (the GUI exits by itself when MAIN's side of the link closes, which
writes `BFIN_CFI_DUMP`) and must hold the file's body at 0x10000 byte for byte with
sector 0 -- the CDJ-2000's GUI loader, in no update file -- and the top 16 KiB untouched.
2026-09-23: PASS both ways for an NXS GUI body (Ver1.20 -> Ver4.20 on the rollback,
992 records of 2048 bytes each way). Beyond it: the real sector-0 loader (not dumped)
and a power cut while programming.

**More of the player's own paths (2026-09-24).** `cosim_scenario --usb` plugs the
card image in as a USB stick instead of the SD card (USB SOURCE key at 12 s); stock
4.33 loads, plays and counts from it (`runs/cosim/usb-7`), writes included: MAIN writes
to the stick at boot and at a load, and those writes used to STALL for good. Two USB
host rules fixed that: a DMA-filled OUT buffer goes on the bus in the host's schedule
(a microframe later), not the moment the DMAC is done, so the driver's own BVAL after
the DMA meets a full buffer instead of sending a zero-length packet; and CURPIPE = 0 on
D0FIFO/D1FIFO selects no pipe, so a transfer the driver starts before it picks the
pipe waits for it. `CDJ_USBH_TRACE=scsi` prints the mass-storage commands and their
statuses only; `=scsi+write` adds the full register trace for 1500 lines after the
first WRITE(10).

`--load2-row N` adds the next track while the first plays (steps `load2`, `stream2`);
`--then KEY:SECONDS[,...]` presses more keys afterwards (NEW FIRMWARE's `nf_cosim`
syntax). The DSP model now does what the DSP program does on the mid-manager command
`+0x7cb0 = 1/2` (0x800429e0 -> 0x80034c08): the record table, both fill levels, the
position report and the status blocks cleared, `+0x7cd4 = 0xff`. Before that a second
LOAD (and a CALL to a memory cue) found the old levels still up and MAIN never sent
the new stream (`CDJ_DSP_FLUSH=0` restores the old behaviour for an A/B). Still open
after it: MAIN then re-opens stream buffer 2 every 40 ms, because the model does not
fill the status blocks +0x8180/+0x81a0 (the record byte at +0x81a4 MAIN compares).

**Jumps, cues and the next track (2026-09-24).** What MAIN 4.33 expects from the DSP
beyond a plain load, each rule taken from MAIN's or the DSP program's code and now in the
model (each can be switched off with its variable set to `0`, for an A/B):

- *Jobs* (`CDJ_DSP_JOB`, `CDJ_DSP_JOB_ADVANCE`). MAIN's seek routine 0x041b699a moves the
  deck to a target (a memory cue, the cue point) in steps: it posts a job through
  `+0x7ba4 = 1`, `+0x7ba8` = a count of half frames (1/150 s; negative = backwards),
  `+0x7bac` = a parameter, and reads `+0x7ba4` back until it is 0 (0x0419fef2). The count
  is min(3/4 of the distance, the level on that side * 2), so the steps shrink: 204, 68,
  23, 6, 1, 1 half frames on a jump to a cue at 15.26 s (`runs/cosim/cue-12`). The model
  answers 0, moves the position by the count and moves the level from one side to the
  other. Unanswered, the jump ended in E-8302 (000F) (reason -13, 0x041b6b7e).
- *Levels.* `+0x7cd0` is the audio the DSP holds ahead of the position and `+0x7ccc` the
  audio behind it, in CD frames (a backward job takes its count from `+0x7ccc`,
  0x041b6a0e). Byte 1 of a class-1 header is the stream buffer (1 = ahead, 2 = behind;
  byte 2 is open = 1 / data = 2); the model used byte 2, which booked all of the data
  behind the position.
- *The flush* (`CDJ_DSP_FLUSH`): `+0x7cb0 = 1/2` clears the DSP's record table, both levels,
  the position report and the status blocks, and reports `+0x7cd4 = 0xff`.
- *Seek fields:* a class-1 header of buffer 1 with `+0x8154/+0x8158/+0x815c` starts the
  record at frame `+0x815c` plus `+0x8158` samples (1152-sample MPEG frames). It places the
  deck only for the stream that named the record, before any job or state request: after a
  jump has landed MAIN re-opens buffer 1 from another frame, and the deck stays on the cue.
- *Cue and hot cue slots:* in `+0x7c80`, `+0x7c84` is a slot number, not a position (plus 5
  for 0x12/0x22). On stock 4.33, slot 0 is the cue point, 1 is hot cue A and 2 is B.
  `0x11/0x12` *record* a slot at the running position if it is not held yet (0x80043ea8)
  and leave the play state alone: REC MODE + A while playing keeps playing.
  `0x21/0x22` *jump* to a held slot and play, unless the deck is in cue standby
  (0x80043f20). A hot cue called from the card (CALL held, then B) arrives as
  `+0x7c9c = 0x31` command 1 with B's point, then `0x21` slot 2; the model records that
  point, so B can be jumped to again later. `+0x7cb0 = 1` (a new track) empties the slots
  and `+0x7cb0 = 2` keeps them (0x800429e0). Slot 0 keeps its own bookkeeping: the
  track's start after a load, and where a jump landed.
- *Event 5* (`CDJ_DSP_EVENTS`): posted after a record joins the DSP's table (0x8003079c)
  and after each job, as the DSP does when its levels move.
- *Status-block record bytes* (`CDJ_DSP_STATUS_RECORD`): the record of a stream open goes
  into the low byte of `+0x81a4` (buffer 1) or `+0x8184` (buffer 2), which MAIN's stream
  worker compares before and after an open (0x041ad1f2, 0x041ad374).

With these, stock 4.33 on aconcert-1g does CALL > to a memory cue, PLAY from it, CUE back to
it and PLAY again with no error (`runs/cosim/cue-13`), and a second LOAD while playing shows
the new track with its overview and BPM and runs its time (`runs/cosim/load2-8`). On a
track with hot cues (`runs/cosim/hc-2`): REC MODE + A records A at 9.82 s and the deck
plays on, A jumps back there and plays, CALL + B streams from B and parks on it (14.788 s,
B = 14.789 s), PLAY plays from B, and B again jumps to it. Open: the second LOAD streams
nothing new into buffer 1 when the next track was not preloaded; after a hot cue jump
MAIN's next PLAY sends `+0x7ba0 = 3`, as if the deck were paused (one PLAY press does
nothing visible, the second pauses), which belongs to the still open meaning of the
`+0x7ba0` requests 2 and 3; and the red NEEDLE label blinks during playback, which a real
player does not do.

**The link stall after TAG LIST was the GUI simulator's.** A list answer of exactly
32 words (`拡張 SndSize=32W`) is a 64-byte payload, the length of a status record, and the
live link took it for one: it carried the pending announcement onto the payload's bytes
58..63, re-stamped them as a record, and kept the announcement pending, so the GUI never
finished the receive and MAIN waited 5 s on every exchange after it ("bAnsReceive ...
(Cmd=0x0)"). The receive's buffer says which it is -- a record goes to 0x00f00000, a
payload to 0x00f00040 -- and the link now asks it (patch 14, installed in `bin/cdj-run`
2026-09-24). On aconcert-1g the stall came on the first library browse; now the stock
self-test passes there and TAG LIST, BROWSE, INFO, BROWSE keep 333 exchanges a second
(`runs/cosim/b9-2`).

**A jump to a cue.** After the flush stock MAIN re-streams from the cue with the DSP's
own start fields on the first buffer-1 data header: +0x814c the byte, +0x8154 frames to
decode and discard, +0x815c the first frame heard, +0x8158 samples into it (r55, CALL >
to a memory cue: frame 532 + 1008 = 13.92 s). The model now puts the position there
(`starts record N at frame F` in its log). Buffer 2 is not the deck's: loading track 2
it gets the last second of track 1. MAIN re-opening buffer 2 every 40 ms is the open
problem (the status block +0x81a0/+0x81a4 is empty in the model).

`boot_vm --gui-flash FILE` boots the GUI from a flash image instead of an update file:
the ELF is built from the boot stream in FILE at 0x10000 -- where the GUI's updater
programs it -- and FILE is the CFI flash (`tools/cdj_gui/flash_boot.py`). So a
`BFIN_CFI_DUMP` taken after an update can be the next run's GUI. The stock and NXS dumps
of `runs/guiupd/check-1` rebuild the same ELF, byte for byte, as their update files, and
the stock one boots to the browser (`runs/cosim/guiflash-1`). The board's sector-0 loader
is still not run; nothing here has a dump of it.

Three things made that possible besides the shared time, all in the same change: the
GUI's 200-byte reads are its line drain after every record, and the zeros
`run_headless` feeds them (`BFIN_SPORT_RX_ZERO_200`) kept the line from ever going
quiet -- three seconds after every answer from MAIN, the old "3.7 s per step"
(`--cosim` removes them); the DSP model names the record being played from the first
stream open after a load (see `cdj_dsp_model_stream_open`), which is what the time
display needs for compressed tracks; and the display is placed by the DMA's frame
start (patch 14), which put the browser's title row back on screen.

**The update file is not what the emulator boots, but the emulator can take
it.** The board loads `firmware/main-firmware.bin` -- the address-zero flash
image, decoded from `C2KMAIN.UPD` by `tools.cdj_gui.main_unpack` -- into its
NOR flash model: a CFI02 device in RAM with the geometry the firmware's own
erase commands describe (63 sectors of 64 KiB and eight of 8 KiB at the top),
so the settings sectors the firmware erases and rewrites never reach the file.
A modified image is tested by putting it there. The other way in is the
player's own: a firmware update from a USB stick, and that runs end to end,
see "A firmware update" below.

## A firmware update

The type-A socket is the SH7764's own USB 2.0 host/function module at P4
0xfe400000 (hardware manual section 21; `emulator/qemu/cdj2000_usbh.c`),
not the chip at 0x01000000, which is the type-B function controller.  The
module is a QEMU host controller with one root port, so a stick is QEMU's
`usb-storage` on a raw disk image -- `boot_vm --usb-stick IMAGE` adds
`-drive if=none,id=usbstick,format=raw,file=IMAGE -device
usb-storage,drive=usbstick,removable=on` -- and the descriptors, the bulk-only
transport and the SCSI commands are QEMU's.  What the board models is the
register contract the Cente USBH driver relies on: pipes, the FIFO ports, the
DCP's setup/data/status stages, the transaction counter (the counted packet
puts a SHTNAK pipe to NAK, which is what lets the driver reload it for the
CSW), BRDY/NRDY/BEMP/BCHG/SACK/SIGN, USBI on INTEVT 0xc60 with its level from
INT2PRI12, and the DMAC side door: bulk reads of a maximum packet or more go
through DMAC channel 0 reading the D0FIFO burst port at 0xfe400180 (TCR in
32-byte units), which the board's DMAC hands to the module and completes on
DMINT0 (INTEVT 0x640).  `CDJ_USBH_TRACE=1` prints every register access,
packet and DMA; the board registers two ports because QEMU slips a full-speed
hub in front of a device plugged into a bus with a single free port, and the
driver then enumerated the hub (update-3).

**A hub on purpose.** `--qemu-arg=-device --qemu-arg=usb-hub,id=hub0,bus=usb-bus.0,port=1,high-speed=on`
puts a USB 2.0 hub (one transaction translator; `qemu-usb-hub-high-speed.patch`)
on the root port, and a stick goes behind it with
`usb-storage,drive=...,bus=usb-bus.0,port=1.1` instead of `--usb-stick`;
without `high-speed=on` it is QEMU's USB 1.1 hub.  The module reaches a
device behind a hub the way the SH7764 does (manual 21.3.39): DEVADDn's
USBSPD must be the device's speed, and a full-speed device behind a
high-speed hub answers only when UPPHUB/HUBPORT name that hub and port
(split transactions).  `tests/test_usbh_hub.py` enumerates through both hubs
without firmware.

The updater is the application's (`UpDtae_TASK`, state machine 0x2d68b2),
not the loader's: the boot ROM's second stage only unpacks the loader at flash
0x10000 when the packed application's checksum fails, so the loader is the
recovery path.  The task runs only in the boot mode the panel reports: with
payload byte 16 bit 2 and byte 19 bit 1 -- the RELOOP/EXIT and USB keys, by
the firmware's own service-mode name table -- down at power-on,
0x28d3cc sets GuiCom mode 2 with sub-mode 1 and the task looks for
`C2KGUI.UPD`, `C2KDRIV.UPD`, `C2KMAIN.UPD` and `C2KPANL.UPD` in the stick's
root for three seconds after its start (the mount lands at 3.5 s, in time).
`CDJ_PANEL_FRAME=00000000000000000000000000000000040000020000` is those two
keys held.  A file is taken only if its header version (bytes 0x13, 0x15,
0x16) is greater than the running 4.33 (0x2d58e4), and its CRC-16/XMODEM
trailer must match.  The MAIN file is programmed by 0x2d6116: the
application area 0x40000..0x3dffff is erased in 64 KiB sectors and the
S-records above 0x40000 are written word by word; the boot ROM and loader
are carried in the file but not touched.  The GUI, drive and panel files go
to their boards over the link and the panel UART, which needs the other
boards running.

`tools/cdj_main/make_upd.py IMAGE OUT.UPD --version 4.35` builds a file the
updater accepts from any flash image -- header, S-records (all-zero records
omitted, as the original converter did), CRC -- and rebuilds the stock
`C2KMAIN.UPD` byte for byte from the stock image.  The recipe, run
update-19: a 64 MiB FAT32 stick made with `make_sd_image` from a directory
holding the file, `boot_vm --no-gui --no-peer --seconds 900 --firmware
IMAGE --usb-stick STICK --qemu-arg=-trace --qemu-arg=pflash_* --pmemsave
0,0x400000,flash-after.bin` with the panel frame above; the -D log then
carries every erase and program, `flash-after.bin` is the flash when the
console has printed `*** Update END ! ***`, and `--firmware flash-after.bin`
boots it.  Programming runs at about 6 KB/s of guest time (every word is an
unlock sequence and a status poll), so the 2.4 MB take some seven minutes.

**The recovery path** (runs update-21..24).  When the packed application's
checksum is wrong -- `--firmware` an image with one 64 KiB sector inside it
blanked, the shape of an update that lost power -- the boot ROM's second
stage unpacks the loader at flash 0x10000 instead, and the debug console
(`CDJ_DEBUG_CONSOLE=1`, the third serial port) shows its banner, `Cente
USBH-MSC sample program` with a `login:` prompt that wants nothing.  The
loader mounts the stick with its own USB stack ("UHMS[0]: drive C:") but
runs its updater only in the same key mode as the application: with no keys
it idles for ever (its mode word 0x46a9c24 reads 1, the updater wants 2),
with `CDJ_PANEL_FRAME=...040000020000` it erases 0x40000..0x3dffff and
programs the file in under two minutes of guest time, five times faster than
the application's updater, and prints the same `*** Update END ! ***`.  The
flash afterwards is the stock image byte for byte except the marker the UPD
carried, with the ROM and loader untouched.  Both updaters read the header's
flag byte 0x1f: `'0'` programs from 0x40000, `'1'` from address 0 -- the ROM
and the loader included -- which is why `make_upd` refuses to write anything
but `'0'`.

**The GUI update over the link** (runs update-26..28).  With the GUI board
running -- the original 2000 firmware, `firmware/gui-boot-memory.elf` on
`emulator/cdj2000-gui.hw`, connected as in the two-board recipe -- and a
stick holding `C2KGUI.UPD`, the updater's index-1 path hands the file to the
GuiCom engine (0x4212924/0x42154f0: message 0x6d8 with the buffer and the
length, 0x1ec024) and MAIN streams it: status records with halfword 13 at
0x102/0x105, one 16-byte opener, then 992 records of 2048 bytes -- a 4-byte
header and 2044 bytes of file each (`decode_link_dump` shows them).  The
file must be newer than what the GUI reports (0x2d58e4 compares the four
header digits with 0x04c08614, the GUI's 4200), so the stock 4.200 file is
dropped in state 6 with "nothing to do" (update-26) and a copy with the
header bumped to 4.210 and the CRC-16/XMODEM recomputed over all but the
last four bytes, stored big-endian in the last two, goes through
(update-27): the GUI draws "GUI  Ver4.20 -> Ver4.21" with a progress bar,
runs its checksum (0xb7f348) and its commit engine (0xb799c8: erase the
part, program the image -- the routines `CDJ2000-revival/evidence/r228`
read out of the firmware), reaches 100 % at t = 170 s and shows "Firmware
update is complete. Turn the power off/on before using."; MAIN's updater
goes 9 -> 0xf0 -> 0xff and prints `*** Update END ! ***`.  The simulator's
flash is memory only; `BFIN_CFI_DUMP=<path>` (with `BFIN_EXIT_AFTER_WALL`
so the simulator exits by itself) writes it out at the end.  Update-30's
dump, 33 sector erases and 1 007 620 program commands later, is the stock
image's sector 0 untouched followed by the *whole update body* -- boot
stream and resource tail, contiguous, 0x1ec000 bytes -- at flash 0x10000,
with not one byte differing.  That is the GUI's real flash layout, and it is
not what `physical_flash_image()` assumed (stream at 0, gap behind it): the
64 KiB in front of the stream are never touched by an update and are not in
the file.  The resource tail sits at the same place either way, so the
simulator's image worked all along.  The transfer is not always delivered:
update-29's first 2048-byte record was announced and never handed to the
firmware, and the run went nowhere -- a link-model stall to keep in mind.

Two board bugs stood in the loader's way and are fixed: it ticks from TMU4
in the second timer unit (0xffdc0000), whose interrupts the board had not
routed (INT2PRI1, INTEVT 0xe00/0xe20/0xe40), and it runs the panel DMA on
channels 4/5 where the application uses 3/4, so completions now arrive on
the vector of the channel that ran them (DMINT0..3 = 0x640..0x6a0) instead
of on a vector fixed per role.

**What the SOURCE key costs.** Measured with `boot_vm --source-key usb
--source-key-at 40` and `CDJ_PANEL_HOLD_MS=2800` (the default 300 ms hold
reaches MAIN -- `0x04c084d4` goes to 1 -- but the GUI never learns of it): the
`Wait` platter appears six seconds after the key, animates at about 2.4 frames
a second, and the GUI's browse requests switch to the USB source about a
minute later. None of that is interpreter speed: the GUI board runs at
2-5 MIPS the whole time. The platter is the router's answer to a source whose
media state (status word 26) MAIN leaves at zero, which without a USB host it
always does; the latency and the frame rate are the rate at which the GUI
parses MAIN's status records, and MAIN's answers to the GUI's ~60 requests a
second arrive in one burst every 3.000 s -- hundreds of them 0.1 ms apart
behind one status record. MAIN builds a fresh status record on that same
3 s cadence when nothing changes, and a key is copied into the record built
while it is down, which is why `panel_control` holds a press for 2.8 s.

Both smelled like a completion reported inside the arm write, before the
task that waits for it is waiting, so each side got a switch that delays it
by a frame's time on the wire (the SPORT transmits at SCLK/34, about
2.9 Mbit/s, so a 64-byte record is ~180 us; the receive clock comes from
MAIN): `CDJ_LINK_TX_US` on the board and `BFIN_SPORT_RX_US` on the
simulator, the latter on the 64-byte record receives only. Measured, each
alone at 500 us and 200 us: the GUI-side delay left the screen black until
t94 in one run and the GUI silent for 45 s in another, the board-side delay
left two boots of three without a player screen. Together with a deep
receive ring on the GUI side (`BFIN_LINK_DEPTH=128`, so a plain record
cannot land on an announcement before its payload is read) the board-side
delay boots cleanly -- three of three -- and in one run of three the
browse requests moved to the USB source within ten seconds of the key
instead of a minute; the platter still came four seconds after the key at
~2 fps, and MAIN's idle cadence stayed at 3 s. That is not enough to change
a default: the two protocol tasks are balanced against each other by timing
on both sides, and every switch is off unless set. The launchers keep the
configuration that boots six times of seven.

The same cadence decides every key. A click in the `view_vm` window holds
the key 3.3 s, long enough to span one of MAIN's records, and the screen
follows about five seconds after the click. The firmware tells a short
press from a held one by whether the key is still down in the *next*
record, so a held key on this link is one held across two record builds:
Shift-click holds 6.5 s. Measured on `MENU`: 1.5 s and 3.3 s open the CUE
LINK box, 7 s opens the UTILITY screen, with its list empty because the
entries are payloads MAIN does not deliver. A second click on the same key
while the first is still down is refused with the time left: the board
queues presses one behind the other, and a queued MENU closes what the
first one opened, which is what repeated clicking looked like. Right-click
holds a key down until the next right-click.

MAIN's RTOS tick, read back through the monitor: 120-880 a second with the
old interrupt patch depending on host load, ~830 of the programmed 1000 with
the decline fix, the real 54 MHz timer clock and the Windows timer resolution
raised to 0.5 ms, and the full 1000 with QEMU's main loop waiting for less
than a millisecond (a patched `util/main-loop.c`; `CDJ_MAIN_LOOP_HIRES=0`
switches it off). At the full rate the GUI board double-faulted at
`0x00b99196` in every run until the launchers set
`BFIN_LINK_ANNOUNCE_STICKY=1`; with it, three of three 90 s boots at 1000
ticks a second were clean. `CDJ_TMU_FREQ` still overrides the timer clock; the
old default of 270 MHz asked for 5000 interrupts a second that the guest never
serviced, and is gone from the launchers.

Measurements are only worth anything on an idle host. A configure script or a
compile running alongside halves the simulator's throughput, and it did so
twice during this work before the rule was learnt.

## Environment

| variable | does |
|---|---|
| `CDJ_QEMU` | path to `qemu-system-sh4` if it is not on `PATH` |
| `CDJ_BFIN_SIM` | path to the Blackfin simulator, default `bin/cdj-run` |
| `CDJ_QEMU_DLL_DIR` | directory of the DLLs a MSYS2-built QEMU needs |
| `CDJ_FIRMWARE_DIR`, `CDJ_PACKETS_DIR`, `CDJ_RUNS_DIR`, `CDJ_BIN_DIR` | move the working directories |
| `CDJ_SDRAM_FILL` | what MAIN's SDRAM holds at power-on: a hex byte (`00`, `ff`, `a5`) or `random[:seed]` (a repeatable xorshift stream). QEMU's zeroed RAM hides a read of memory nobody initialised, which a real SDRAM does not; run a scenario with two or three fills and compare. Default: zeros |
| `CDJ_GUI_SDRAM_FILL` | the same for the GUI board's SDRAM: one hex byte (`00`..`ff`), passed by `run_headless`, `view_ui` and `nxs_vm --gui-sim gdb` to the simulator as `--memory-fill`, ahead of `--memory-region` (the option only reaches regions added after it). GNU simulator (`cdj-run`) only, so `nxs_vm` refuses it with its default fast GUI, and one byte, no random mode. Default: zeros |

The board itself takes a long list of its own, all read with `getenv` in
`emulator/qemu/`: `CDJ_INPUT_PORT`, `CDJ_PANEL_KEYS`, `CDJ_SD_INSERT`,
`CDJ_SD_READ_BPS`, `CDJ_USB_READ_BPS` and `CDJ_READ_LOG` (the media's read
rate in guest time and a log of the reads; "Media read speed" below),
`CDJ_STRESS`, `CDJ_STRESS_SEED` and the knobs it presets (media latency and
stalls, MAIN stalls, DSP lag; "Stress mode" below), the power-on faults
(`CDJ_FLASH_*`, `CDJ_DSP_HPI_*`, `CDJ_DSP_HINT_BUSY_S`, `CDJ_USB_STOP_HELD_S`;
"Hardware that fails at power-on" below), `CDJ_GUI_RESET` and `CDJ_LINK_CUT`
("The GUI board's reset line and an open link" below),
`CDJ_DSP_ABSENT`, `CDJ_USB_ABSENT`, `CDJ_ATAPI_ABSENT`, `CDJ_BUS_TRACE`,
`CDJ_USBH_TRACE` (the USB host module: registers, packets, DMA),
`CDJ_PANEL_SCIF_TRACE`, `CDJ_DMAC_TRACE`, `CDJ_WATCH` (writes to a word, with
the PC), `CDJ_PANEL_FRAME` (the panel's 22 payload bytes, held),
`CDJ_LINK_TRACE` (arm, acknowledge and gate lines with virtual-clock stamps,
and the header words of every request delivered), `CDJ_LINK_TX_US` (off),
`CDJ_LINK_RX_GAP_US` (the least guest time between two GUI frames going into
MAIN's receive buffer, default 2000: the simulator delivers frames in bursts
and two of them 0.1 ms apart made GuiCom_RcvTASK read the second twice --
an injected LOAD taken twice failed the load in `trackload-42-final`; 0
restores the burst) and `CDJ_LINK_RX_HANDOVER=answer` (hand the next queued
frame over only when MAIN transmits; measured worse in `trackload-48-launch2`
and kept for the A/B),
`CDJ_NO_PANEL` and `CDJ_NO_USB_POWER` (the two input bits of GPIO
`0xfff10060` the board holds high: the panel-present bit and the USB power
switch's sense line, whose absence made MAIN raise caution `0x92` "USB Error"
every 50 polls), `CDJ_DSP_ACK` (the DSP model zeroes its control block once
MAIN has seen it up and answers the request words a track load and its PCM
stream write there; off, an experiment -- see "Loading a track"),
`CDJ_DSP_TRACE` (firmware pages, mailbox, every acknowledged request -- the
format command +0x8100 with its whole parameter block +0x8104..+0x8124 -- a
per-second census of the control block, every event posted),
`CDJ_DSP_READ_TRACE[=LO-HI,...]` (MAIN's reads of the window, which is RAM
and otherwise leaves no trace: an overlay over the hex offset ranges, by
default `7b80-7d00,8100-81e0`, reports each new word/PC pair as `new reader
+0x7ccc by pc 0x041be168` and a per-second `reads t=...: +OFF@PC=COUNT`
census; a transfer's own copy counts as `dma`, gdb and monitor accesses not
at all; slows those window pages), `CDJ_DSP_EVENT_PROBE=<start s>[:<interval s>[:<codes>]]`
(post DSP event codes to MAIN on its interrupt line -- irq 0x7f, bit 24 of
0xffd4005c, GPIO 0xfff10040 bit 4, the code in bytes 2/3 of window+0xffe8:
byte 2 is the class the player task switches on, byte 3 a parameter --
one every interval from the start second on; `<codes>` is a range
`<first>-<last>` (default 1..13) or a list `0x100,0x200,...`. Measured:
every code is acknowledged within a millisecond (trackload-50/51b); class
1, 2 and 5 events are dropped unless the report number below has changed
(trackload-55); a class-1 event with a new number is "segment finished" --
MAIN pops its segment queue, finds nothing, unloads the track and its time
fields turn from blank to 00:00 (trackload-56/57); class 3 makes MAIN write
window+0x7ba4 = 1 and wait 6 s for the DSP to clear it, then E-8302 000F
(trackload-55)), `CDJ_DSP_REPORT_ID=<n>` (the DSP's report sequence number
at window+0x7cd4, which MAIN compares with its copy before handling a class
1/2/5 event and copies afterwards; the model writes n+1, n+2, ... there
before each event it posts), `CDJ_DSP_SLOT_REPORT=<state>` (after the
load's closing commands 4 and 2 write that state into the four slot-table
entries at window+0x7ce0 with the position words +96/+100 -- 22050ths of a
second and CD sectors, the reader divides +96 by 294 -- then post the event
`CDJ_DSP_SLOT_EVENT` (default 0x100, 0 = none); PLAY makes it state 3, and
from then on the position advances and the entries are rewritten every
`CDJ_DSP_SLOT_PERIOD_MS` (500); state 2 plus the event got E-8302 in
trackload-52/57 -- the entry is read, its vocabulary is still open),
`CDJ_DSP_PLAY_EVENT=<code>` (the event posted with each periodic state-3
report instead; default none -- class 0 code 1 there made MAIN re-stream
in a loop and stop with E-8302 C611, trackload-69), `CDJ_DSP_CONSUME=<units
per second>` (while the slot state is 3 the DSP consumes: both fill levels
+0x7cd0/+0x7ccc go down and the per-buffer status words +0x81a0/+0x8180 go
up by that many units -- 40 units book one 9408-byte PCM transfer of 53.3 ms,
so 750 is real time; trackload-67 measured that MAIN does not poll the
levels: nothing happened until an event came; since trackload-71 only
buffer 1 is consumed), `CDJ_DSP_REFILL_EVENT=<code>` with
`CDJ_DSP_REFILL_LOW` (default 20: post that event once whenever buffer 1's
level falls under the mark -- trackload-71: MAIN answered class 0 code 1
with a stop and E-8302 even before the buffer was empty, so class 0 is not
the refill path while playing), `CDJ_DSP_STATUS_FLAGS=1` (raise the two
buffer-active bits the stream worker reports to the player, +0x81ac bit 24
and +0x818c bit 25, while the slot state is 3; trackload-73: no visible
effect). What did hold: trackload-72 -- class-5 events with a fresh report
number every 500 ms while playing (`CDJ_DSP_PLAY_EVENT=0x500
CDJ_DSP_REPORT_ID=1 CDJ_DSP_CONSUME=750`) made MAIN stream buffer-1 data
following the position in +0x81a0 every half second without an error; the
deck position word and the time display still did not move),
`CDJ_DSP_POSITION=1` (the DSP's position report block +0x7bf0..+0x7c60 that
MAIN's reader 0x19e568 takes every tick: position in CD frames at +0x7c10,
sample offset in the frame at +0x7bf4, the load-queue record id at +0x7c14
from the +0x8100 = 2 command's +0x8120; trackload-88 -- the time display
runs from PLAY with the track's real length, see "Switching to a medium"),
`CDJ_DMAC_TRACE` (every DMA start
with channel, SAR, DAR, TCR, CHCR and role), `CDJ_SDHI_TRACE` (every SD
command; walking the card image's FAT for the block addresses says which
file a read was -- `runs/nxs-swap/trackload-39-final/fatmap.py` does that)
and more. The simulator likewise: `BFIN_MAIN_LINK`, `BFIN_GUI_OUTPUT`,
`BFIN_GUI_COLOR`, `BFIN_PPI_DMA_DELAY`, `BFIN_PPI_SCANOUT`, `BFIN_SPORT_TX_OUTPUT`,
`BFIN_SPORT_RX_US` (off), `BFIN_LINK_REPEAT_ANNOUNCED` (on: a payload MAIN's
record still announces is handed over again when the firmware arms for it),
and the time-base knobs above: `BFIN_TIME_BASE`,
`BFIN_CCLK_HZ`, `BFIN_PPI_FPS`, `BFIN_SPORT_RETRY_US`, `BFIN_WALL_LAG_MS`,
`BFIN_STATS`, `BFIN_EXIT_AFTER_WALL`, `BFIN_EXIT_AFTER_TICKS`,
`BFIN_MEM_FAST`. Each is documented where it is read.

The simulator's diagnostic probes -- every `BFIN_*_TRACE`, `BFIN_PC_*`,
`BFIN_*_DUMP`, watch, peek and poke variable -- are behind one gate. Setting
any of them puts the whole per-instruction probe path back, which is what the
probes need and costs about a third of the throughput; a plain run pays one
branch per instruction for them. The simulator says `bfin: probes on (NAME is
set)` on its log when that happens, so a slow run can be explained.

### The real DSP core (`CDJ_DSP_CORE=c6727`)

On the CDJ-2000 (not the NXS profiles) `CDJ_DSP_CORE=c6727` replaces the
behavioural DSP model with the C6727 on the C66x core of cdj-nxs2-qemu
(`emulator/c6x/`, see its `VENDORED.md`): MAIN loads the DSP program from its
own flash through the HPI window and the 4.33 program decodes and plays the
track. The model's switches (`CDJ_DSP_ACK`, `CDJ_DSP_POSITION`, ...) do not
apply. With it:

- `CDJ_DSP_PCM_TAP=FILE.wav` -- every frame the DSP sends to the DAC, 44.1 kHz
  16-bit stereo on the DSP's own clock; the header is rewritten every second,
  so a run stopped with `taskkill /F` still leaves a valid file;
- `CDJ_DSP_SPDIF_TAP=FILE.wav` -- the same for McASP2, the S/PDIF transmitter
  (the coaxial digital out): same file format, same clock, same log lines
  ("S/PDIF tap frame N ..."). Off unless set. With both taps set, the two
  outputs of one run can be compared frame for frame; the stock sends the
  same samples to both, within one LSB of rounding on some frames;
- `CDJ_C6727_REPORT_S=N` -- a status line every N s of guest time (`ms
  behind` is the core's lag behind the virtual clock now, then its range
  since the last line in us, + behind, and the McASP halves the core has held
  back so far); `CDJ_REPORT=1` adds the exit reports;
- `CDJ_DSP_AUDIO=1` -- the output on a host voice: `-audiodev ...,id=cdj-dsp`
  if one is given, QEMU's default backend otherwise;
- `CDJ_DSP_WINDOW_TRACE=1` -- research, off by default: one line per MAIN write
  to the window's control words (`+0x7b00..+0x7d3f`, `+0x8100..+0x813f`), the
  write counterpart of `CDJ_DSP_READ_TRACE` (which watches the behavioural
  model's window, not this core's). A line reads `cdj2000-win: +OFFSET size N =
  VALUE t=SECONDS pc=PC pr=PR`: the value as written, guest time, the storing
  instruction's `pc` and MAIN's `pr`, so a write names its writer without a gdb
  watchpoint (those stop the guest at every hit on this RAM). The words MAIN rewrites all
  the time are left out (98 % of the lines of a stock run: the rate words
  `+0x7bc0`, `+0x7bc4`, `+0x7bd4`, and the ones rewritten about 333 times a
  second, `+0x7bc8`, `+0x7bcc`, `+0x7bd0`, `+0x7bdc`, `+0x7c00` and
  `+0x7c50..+0x7c60`); `CDJ_DSP_WINDOW_TRACE=all` logs them too. Lines go to
  `qemu-stderr.log`;
- `CDJ_C6727_SLACK_US=N` -- hold MAIN while the core is more than N us
  behind the virtual clock (at least 50; 0 never holds it). Unset, the slack
  is one 100 us chunk: on the board MAIN reads the DSP's present, and the core
  is also never more than 50 us ahead, so what MAIN reads (the position, the
  answers to its commands) is from 0.05 ms ahead to 0.2 ms behind the DSP.
  2000, which earlier recipes set, lets that wander from 1 ms of the DSP's
  future to 3 ms of its past with the DSP's load. Only under `-icount`
  (`boot_vm --cosim`, which Windows does not have): without it the virtual
  clock is the host's, holding MAIN only stalls its main loop, and the board
  ignores a set value with a warning.

The core decodes the C67x+ instruction set only, as the chip does: a C64x,
C64x+, C674x or C66x word (a unary `.L` such as `mvk .L`, a packed op, SPLOOP,
a compact fetch packet, an MVC to a control register the C6727 lacks) stops it
where it would run, with `c6727: core stopped (undefined instruction) at PC,
word W` in the log. Compiled code (`C66X_JIT`) only runs where its bytes match
the module, so this covers everything a module was not built from. The same
rule, offline, for a build gate (exit 1 on a hit; `--stock` checks only the
words that differ from stock 4.33, `--skip LO:HI` leaves out a data table):

```
cc -std=gnu11 -O2 -Iemulator/c6x tools/cdj_dsp/c67x_lint.c emulator/c6x/c66x_decode.c -o build/c67x-lint
build/c67x-lint --stock firmware/main-unpacked.bin --app NEW/app.bin
build/c67x-lint DSP.bin 0x80000000
```

A track load and PLAY on Windows, with the twoboard recipe above (the core
kept up there with 0 ms of lag, the tap filled at 1.000x of guest time):

```
python -m tools.cdj_main.twoboard c6727-1 --card CARD --seconds 360 --keys keys.txt \
    --env CDJ_DSP_CORE=c6727 --env CDJ_DSP_PCM_TAP=C:/cdj-build/runs/c6727-1-tap.wav \
    --env CDJ_C6727_REPORT_S=5
```

with `200 press 16.0` (PLAY) in `keys.txt`. `qemu-stderr.log` then shows
`cdj2000-dsp: control +0x7ba0 command ...` and `position ... (c6727)` lines in
the model's format.

#### Finding DSP races and timing faults

All off by default; each reports at exit with `CDJ_REPORT=1`.

| variable | does |
|---|---|
| `CDJ_C6727_L1P_WATCH=1` or `LO:HI[:PREFETCH]` | logs the first fetch of each 32-byte code line in the range (default `0x10030000:0x1003ffff`, the code MAIN reloads; PREFETCH 4 lines), and every HPI or dMAX store that changes a line already fetched: on the chip the L1P does not snoop, so such a line runs its old words until it is evicted. Eviction is not modelled, so a hit is a candidate, not a proven stale run. |
| `CDJ_C6727_BREAK=PC[,PC...]` | logs A0..B31, the cycle and the DSP time each time the core reaches an execute packet at PC (up to 8, first 64 hits), and goes on. |
| `CDJ_HPI_DUMP=DIR` | `iram.bin` and `sdram.bin` at exit (also without `CDJ_REPORT`). `CDJ_HPI_DUMP_SDRAM=MiB` dumps more than the first MiB. |
| `CDJ_HPI_DUMP_AT=PC` or `SECONDS`, comma-separated | the same dump into DIR (`iram-N.bin`, `sdram-N.bin`) the first time the core reaches PC, or the DSP clock reaches the guest second; the run goes on. |
| `CDJ_C6727_WPORT=1` | counts two results landing through one unit's write port, or into one register, in the same cycle, and logs the first 32 pairs (the silicon's result is not specified). Load data and compiled code are not checked. |
| `CDJ_C6727_SDRAM_STALL=READ:WRITE` | constant wait states per SDRAM access (the C6727 has no data cache): the pipeline freezes, so only time moves. Turns `C66X_JIT` off. |
| `CDJ_C6727_MCASP_STRICT=1` | the McASP keeps its own clock: a half goes out at its deadline whether or not the core acknowledged the one before (counted as late), COUNT2 of the active count word counts frames down between deadlines, and the core runs in 2000-cycle slices with the dMAX served after each. |
| `CDJ_C6727_DMAX_MBPS=N` | a software dMAX transfer's completion (TCC, interrupt) comes after its bytes at N MB/s, one transfer at a time per engine; the data is copied at once. Turns `CDJ_C6727_IRQ_AFTER_BRANCH` on. |
| `CDJ_C6727_L1P=1` or `stale`, then `[:AHEAD[:BRIDGE]]` | the chip's program cache: 32 KB, direct mapped, 32-byte lines, with real tags (SPRS268E 2.5). A line that is not there freezes the core for its fill: from SDRAM the EMIF clocks of the timing the program itself writes to SDCR and SDTIMR (4.33: a 16-bit bus, 19 or 23 EMIF clocks of three core cycles each), plus BRIDGE cycles (6, a guess), from internal RAM 2. AHEAD (2, 1 to 4): how many lines past the running one the fetch stages have looked up. With `stale` a cached line runs the words it was filled with until it is replaced or the program invalidates it (L1PISAR, L1PICR); the first 32 such fetches are logged. At exit: fills, cycles, and the lines filled most, each with the line it last replaced. Turns `C66X_JIT` off. |
| `CDJ_C6727_BUS=1` | the core shares its memory: software dMAX transfers take the times TI measured (SPRU795D Tables 4-1 to 4-15) and hold the SDRAM for their bursts, the core's own SDRAM accesses take their EMIF time (or the constants of `CDJ_C6727_SDRAM_STALL`) and wait for those bursts, as line fills do, and each word the dMAX or MAIN moves in internal RAM costs the core one cycle (the upper bound of a bank conflict). In place of `CDJ_C6727_DMAX_MBPS`. Turns `C66X_JIT` off and `CDJ_C6727_IRQ_AFTER_BRANCH` on. |
| `CDJ_C6727_LOAD=1` | one line per second of audio: the core's busy share of a McASP half (16 frames, 362.8 us), how many of the 16 frames had gone out when the core stored the last sample of the next half, halves it did not fill or stored into while they went out, and the line fills per half. |
| `CDJ_C6727_IRQ_AFTER_BRANCH=1` | take an interrupt as soon as no branch is in flight, instead of five packets after the last branch. The stock waits for a sector copy in a loop (0x80037FC8) whose branches never leave five free packets, so under the stricter rule a copy that takes time never completes. `=0` keeps the stricter rule with `CDJ_C6727_DMAX_MBPS`. |
| `CDJ_C6727_MHZ=N` | the core clock (default 300). |

A run with the deck's figures, for instance:

```
--env CDJ_C6727_MCASP_STRICT=1 --env CDJ_C6727_L1P=stale --env CDJ_C6727_BUS=1 \
    --env CDJ_C6727_MHZ=271 --env CDJ_C6727_LOAD=1
```

271 MHz is what the 4.33 program sets the PLL to if the DSP's clock input is
16.9344 MHz (384 x 44.1 kHz): PLLM 16, and its SDRAM refresh count (705) is the
usual 7.8 us at a third of that. Not modelled: SDRAM refresh (under 1 %), the
crossbar's own latency beyond BRIDGE, and which fetches past a taken branch the
chip drops.

#### The behavioural DSP model's limits

Without `CDJ_DSP_CORE=c6727` the board runs the behavioural DSP model. It
answers MAIN's commands, not the DSP program, and is fast; use the real core
for anything about audio. Known differences from the real core:

- a hot cue pad pressed while paused does not start playback;
- SEARCH >> with BEAT JUMP OFF leaves the stream looping (`0x01020100`) with
  the position standing.

### Media read speed

Both media models hand read data over as fast as the host reads the image
file: the SD host 20 us of guest time per 512-byte block (`SDHI_XFER_NS`, which
is there for interrupt ordering, not for speed), the USB host a bulk packet as
soon as its IN token goes out. So the reads a medium costs (the walk of
`export.pdb` when a card or stick is mounted, the analysis file, the FAT and
the audio file after a LOAD) take less guest time than on a deck. Three
variables change that; all are off by default, and off is the old timing
exactly:

| variable | does |
|---|---|
| `CDJ_SD_READ_BPS=N` | the card's read rate, bytes per second of guest time. Each 512-byte block reaches the SDHI buffer 512/N s after the command, or after the previous block was drained (never sooner than the model's own 20 us, so N above 25 600 000 changes nothing). Writes are not limited. `boot_vm --sd-read-bps N` sets it. |
| `CDJ_USB_READ_BPS=N` | the stick's read rate: each bulk IN packet the stick answers is held size/N s before it lands in the pipe's buffer, and the pipe reads busy meanwhile. The 13-byte CSW is held too, as it is on the wire; control transfers on the DCP are not. `boot_vm --usb-read-bps N` sets it. |
| `CDJ_READ_LOG=1` | one line per burst of reads on either medium, a burst ending after 50 ms of guest time without data: `cdj2000-sd: reads t=12.380224..16.337157 (3.957 s): 3739136 bytes, 794 commands, 3.593 s added by the rate`. Commands are CMD17/CMD18 on the card and READ(10) on the stick (INQUIRY and the like count bytes, not commands). `=2` also prints every read command with its block address and guest time, `cdj2000-sd: read CMD18 block 0x513796 x8 t=25.212202`; walking the image's FAT for those addresses names the file. |
| `CDJ_USB_XFER_LOG=1` | one line per mass-storage command on the stick, from its CBW on the wire to its CSW in the buffer, with the RTOS task and the code that issued it, and a line per task at exit; see "Who reads the stick" below. |

A value that is not a plain decimal number stops the board (`CDJ_SD_READ_BPS:
not a number of bytes per second: 2M`): a typo that quietly meant "no limit"
would read like a deck that is as fast as the model. The bytes delivered are
the same with and without a rate; only the moment they arrive changes.

The rate is per block (per packet on the stick), and the guest's own time
between two blocks comes on top, as on the deck, where the SDHI has one block
buffer and the card waits while it is full. So N is not a card's rating: it is
the number that makes the emulator take as long as a deck, and it has to be
measured on a deck. **No figure for a real CDJ-2000 is given here, because
none has been measured yet.** Two ways to get one:

1. **Time it on the deck with a known medium.** Write the same image the
   emulator runs (`dd` of `card.img` to an SD card, or to a stick) so both read
   the same `export.pdb`. Film the deck at 120 or 240 fps and count frames,
   five times each, and take the median:
   - *mount*: from the card going in (or the SD / USB key) to the browser
     showing the library. In the emulator this is where `export.pdb` is read
     in full (see the example below);
   - *LOAD*: from the ENCODER PUSH on a track to the track's title and
     waveform on the display.
2. **Measure the bus.** A USB protocol analyser between deck and stick (a
   Beagle USB 480, an Ellisys, or a Linux host with `usbmon` in the path of a
   USB-over-IP bridge) gives the READ(10) commands, their sizes and the time
   from each CBW to its CSW, i.e. the stick's real throughput under this
   firmware. For the card a logic analyser on CLK, CMD and DAT0 of the slot
   gives the clock and the gaps between blocks.

Then run the emulator with `CDJ_READ_LOG=1` and adjust N until the same step
takes the deck's time. Once the rate dominates, a step that reads B bytes
takes about `t0 + B / N`, where t0 is its time with no limit (a little less:
the delay absorbs the model's own 20 us per block on the card and about 15 us
per packet on the stick), so `N = B / (T_deck - t0)` is a good first guess
and one more run settles it.

**Example, measured on the emulator only** (stock MAIN 4.33 and GUI 4.20,
`runs/cards/aconcert/card.img`, `cosim_scenario --playlist-row 4`,
`CDJ_READ_LOG=2`, runs `rs-3`..`rs-6` of 28.09.2026; 1 000 000 is an arbitrary
test value, not a deck's). `export.pdb` is 2 207 744 bytes; MAIN reads
3.12 MB of it (some pages twice) when the medium is mounted, and not again
after a LOAD: the LOAD reads the track's `ANLZ0000.DAT` (8 KB), three
directories, FAT sectors and the audio file.

| medium, rate | mount burst (all reads) | `export.pdb` first to last read | LOAD press to load closed (`+0x7ba0 = 4`) |
|---|---|---|---|
| SD, no limit | 0.354 s, 3.74 MB | 0.294 s | 0.525 s |
| SD, 1 000 000 B/s | 3.957 s (3.593 s added) | 3.296 s | 0.719 s |
| USB, no limit | 0.409 s, 3.28 MB | 0.391 s (749 of 762 reads; 13 more 0.27 s later) | 0.542 s |
| USB, 1 000 000 B/s | 3.590 s (3.280 s added) | 3.370 s (the same 749) | 0.737 s |

The card's mount moves the scenario's later steps by 4 s (library at 16 s
instead of 12 s); the stick is mounted during boot, before the GUI asks, so
there the steps move by about 1 s. With no rate set, the stock scenario's step
times are the same as before the change (12, 16, 19, 21, 25, 25, 27, 39 s).

### Stress mode (`CDJ_STRESS`)

The emulator is kinder than a deck: its media answer a read command at once,
MAIN under `-icount` takes the same nanoseconds for every instruction with
nothing else on its bus, and the DSP keeps whatever pace the host gives it. A
race the firmware loses on a deck now and then is never lost here. Stress mode
puts that unkindness back, reproducibly. Everything is off by default, and off
costs nothing: no timer, no draw, the old timing exactly.

```
CDJ_STRESS=heavy CDJ_STRESS_SEED=7 python -m tools.cdj_main.boot_vm --cosim ...
python -m tools.cdj_main.twoboard NAME ... --env CDJ_STRESS=light --env CDJ_STRESS_SEED=3
```

| variable | does | light | heavy |
|---|---|---|---|
| `CDJ_STRESS` | `off` (or unset), `light` or `heavy`: sets each knob below that is not set to the level's preset. A knob that is set wins, `0` included, so `CDJ_STRESS=heavy CDJ_MAIN_STALL=0:0` is heavy without MAIN stalls | | |
| `CDJ_STRESS_SEED` | decimal seed of every draw, default 1. Each user draws from its own stream (`sd`, `usb`, `main`), so more reads on the stick do not move the card's draws or MAIN's stalls | | |
| `CDJ_SD_LATENCY_US`, `CDJ_USB_LATENCY_US` | each read command (CMD17/CMD18, READ(10)) waits a further 0..N us, uniform, before its first data reaches the driver; on top of `CDJ_*_READ_BPS` | 1000 | 3000 |
| `CDJ_SD_STALL`, `CDJ_USB_STALL` | `EVERY:MS`: one read command in EVERY, on average, waits a further 1..MS ms: the pause of a worn card or a stick's garbage collection. Each stall prints a line: `cdj2000-usb: stress: read READ(10) block B xN stalled MS ms t=T` | 200:20 | 50:150 |
| `CDJ_MAIN_STALL` | `EVERY_US:MAX_US[:any]`: every 1..2xEVERY us of guest time MAIN executes nothing for 1..MAX us while guest time runs on. A stall waits until MAIN could take an interrupt of the highest level (SR.BL clear, IMASK below 15); `:any` stalls anywhere. Needs `-icount` (`--cosim`); ignored with a warning otherwise | 10000:200 | 2000:1000 |
| `CDJ_C6727_LAG_US` | the real DSP core (`CDJ_DSP_CORE=c6727`) runs at least N us behind MAIN's clock, so its answers in the shared RAM come that much later. A `CDJ_C6727_SLACK_US` below N plus 0.1 ms (one chunk) is raised to that | 2000 | 25000 |
| `CDJ_C6727_SLACK_US` | the existing upper bound (above): with the lag, the core is between LAG and SLACK behind, wherever the host puts it | 10000 | 40000 |
| `CDJ_LINK_TX_US` | the existing MAIN-to-GUI frame time (above); 180 us is a 64-byte record on the SPORT wire | | 180 |
| `CDJ_USB_NAK` | `EVERY`: one bulk IN token in EVERY on the stick is NAKed; the USB module tries again a frame (1 ms) later, as the hardware does, and that try draws again | | |
| `CDJ_USB_HALT` | `EVERY`: one CSW in EVERY is answered with a STALL. The driver has to clear the halt (CLEAR_FEATURE ENDPOINT_HALT, then BUF on the pipe); its next IN gets the CSW (BOT 5.3.3). A driver that sends the next CBW instead drops it. Each prints `cdj2000-usb: stress: CSW tag T on pipeN answered STALL t=T` | | |
| `CDJ_USB_SHORT` | `EVERY`: one READ(10) of two blocks or more in EVERY reaches the stick one block shorter, so the stick pads the last block and its CSW has a residue of 512 (a short read, BOT case Hi > Di). Each prints `... READ(10) block B xN one block short t=T` | | |
| `CDJ_USB_READ_ERROR` | `EVERY`: one READ(10) in EVERY fails: the stick gets an LBA past its end, pads the data stage and answers CSW status 1; the REQUEST SENSE that follows answers MEDIUM ERROR, UNRECOVERED READ ERROR (03/11/00). Each prints `... READ(10) block B xN fails, sense 03/11/00 t=T` | | |

No preset sets a media read rate: none has been measured on a deck
(see "Media read speed"), so set `CDJ_SD_READ_BPS` / `CDJ_USB_READ_BPS`
yourself for a slow medium. A value that does not parse stops the board, as
for the rates: a stress run that quietly ran without stress reads like a
clean one. (The two older switches in the table, `CDJ_C6727_SLACK_US` and
`CDJ_LINK_TX_US`, are not checked: a typo there reads as 0.)

The four USB faults (`CDJ_USB_NAK`, `_HALT`, `_SHORT`, `_READ_ERROR`) are in
no preset: each takes the stock driver down an error path rather than only
slowing it, so a run asks for them by name, e.g.
`CDJ_USB_NAK=20 CDJ_USB_HALT=200 CDJ_USB_SHORT=500 CDJ_USB_READ_ERROR=2000`.
`0` or unset is off, and off is the old transport exactly. Each draws from a
stream of its own (named after the knob). The stick stays QEMU's
`usb-storage`; the module only changes a CBW on its way out and a sense on its
way in, so what the stick answers is what a stick with that command would
answer. With `CDJ_REPORT=1` the run ends with the counts:
`cdj2000-usb: stress: injected N NAKs on bulk IN, N halts on a CSW (N CSWs
read after the clear, N dropped), N short reads, N read errors (N senses made
03/11/00)`.

What the board prints: one line with the level, the seed and every knob in
effect, presets marked (`cdj2000-stress: heavy, seed 7: CDJ_SD_LATENCY_US=3000
(preset) ... CDJ_C6727_SLACK_US=30000 ...`, the slack here set by hand), a line per medium with what its
reads get, a line for MAIN's stalls and every 10 s of guest time a summary
(`cdj2000-stress: main t=T: N stalls, S s of T stalled`), the DSP lag in the core's own line, and the stall count at the end
of each `CDJ_READ_LOG` burst.

How the MAIN stall works, and why this one. Under `-icount` the virtual clock
is the instruction count times 2^shift plus a bias; QEMU raises the bias
itself when an idle vCPU under `sleep=off` skips to its next timer. A stall
raises it the same way while the vCPU is between two slices
(`patches/qemu-icount-advance.patch` exports that step as
`icount_advance()`), so guest time stays monotonic and every timer still
fires in order, the ones that fell due in the stall right after it. To the
firmware the CPU was away: the RTOS tick, the DSP, the media and the GUI link
went on, their interrupts are pending, every task is late. That is what a
deck's cache misses, SDRAM waits and DMA on the bus do to it. Delaying the
tick interrupt alone was the other candidate; it leaves every task's CPU
budget as it was. A stall never lands where MAIN runs fully masked
(SR.BL set or IMASK 15): on the deck such a section is a few instructions,
and stretching it by a millisecond makes a state the hardware cannot reach,
an exception handler or a critical section that lasts a millisecond.
`:any` keeps the old behaviour for comparison. Changing `-icount` shift on the fly would slow MAIN
smoothly, but only in factors of two, and needs the same kind of patch.

Reproducibility. With the same seed and binaries the injection is the same
for the same guest behaviour: MAIN's stalls land at the same guest times, and
the n-th read command of a medium gets the same latency and stall. The run as
a whole is not bit-exact: the GUI simulator and the DSP thread keep their own
pace against the host, as they do without stress. So a failure found with a
seed is worth re-running with the same seed a few times, and then with
neighbouring seeds.

First use, 22.11.2026 (stock MAIN 4.33 and GUI 4.20, two clones of the
`aconcert` card as stick and SD card, 31 LOADs and source switches in
300 guest seconds, `cosim_scenario` with the DSP model, 22 runs). MAIN
stopped in its fatal-exception loop (an address error in a heap walk) in 6
of them, always at a source switch or the LOAD after one: 4 of 5 with
`CDJ_STRESS=heavy` and the MAIN stall allowed anywhere (`:any`), 1 of 4 with
the stall kept out of masked sections, 1 of 7 with media stress alone
(`CDJ_MAIN_STALL=0:0`), 0 of 4 with MAIN stalls alone and 0 of 1 without
stress. So the media part is enough to make it; the stall that may land
inside a masked section makes it far more frequent, which is why stalls are
now kept out of such sections by default. The crash itself is the
firmware's to explain: a block on the free list of the export-database
heap has its two header words overwritten.

### The GUI board's reset line and an open link (`CDJ_GUI_RESET`, `CDJ_LINK_CUT`)

MAIN can reset the GUI board: bit 5 of its port 0xfff10048, active low. Without the switch the emulator keeps the bit
and nothing happens on it, so a GUI that MAIN gave up on stays as it is. Both switches need `--cosim` and are off by
default; they are for the CDJ-2000 pair (the NXS board's line is not known).

| variable | does |
|---|---|
| `CDJ_GUI_RESET=1` | the line reaches the GUI simulator: while it is low the board stands still, and when MAIN lets go it boots again, in the same guest time. QEMU prints `cdj2000: GUI reset line low at t=...`, the simulator `the board starts anew at guest t=...` |
| `CDJ_LINK_CUT=FROM:TO[:requests\|:records]` | what the boards send each other between guest seconds FROM and TO is lost: both ways, only GUI to MAIN (`requests`) or only MAIN to GUI (`records`). TO 0 is for good. The reset line is not cut: for the whole flat cable open, leave `CDJ_GUI_RESET` off |

Who does what (stock 4.33 MAIN, 4.20 GUI):

* the boot ROM drives the line low and raises it within microseconds, so every start of MAIN starts the GUI too;
* after that only MAIN's link task pulls it, after 2334 passes of 3 ms without an answer (7 s), for one tick, and again
  every 7 s while the GUI stays silent. A MAIN that hangs before its RTOS, or in the update mode, never does;
* the GUI shows E-8709 by its own clock: 10 000 ticks without a first record, 5000 without a further one.

A cycle of resets shows on the glass: black, the logo or the play screen, "Wait", `E-7023: GUI CPU ERROR`, depending on
what gets through before the next one. A steady E-8709 means that no reset reaches the GUI: MAIN does not run its link
task at all, or the reset line is open together with the records.

Both switches work with `CDJ_COSIM_FAST=1`; the restarted simulator goes on in the same shared memory.

`CDJ_MAIN_POKE` stops MAIN where a test needs it: before its RTOS a branch to itself (0x0009affe) over a function's first
word is enough. Later that only stops one task and the link goes on; the CPU stands still with every interrupt masked
first (0x400ee0ff, then 0x0009affe in the next word). With `CDJ_MAIN_POKE_EVERY_MS=0` the words are written once.

A reset of MAIN itself (an exception with SR.BL set; the SH7764 has no manual reset, its manual sends the watchdog down
the power-on path too) needs `--qemu-arg=-action --qemu-arg=reboot=reset`, because `boot_vm` ends the run otherwise. SDRAM
and the flash keep their contents over it; the port register, the DMAC and the link's receiver do not, so the GUI is
reset with MAIN and the link comes up again.

Limits: the restarted GUI boots the image the run was started with, also if its firmware has rewritten the flash since
(the flash's contents themselves are kept); the other MAIN peripherals keep their registers over a reset of MAIN;
the frame archive counts from f000001 again after a restart, sort it by the time in the name; `cdj-gui-run` does not
model the line and says so.

### Hardware that fails at power-on

The board model is a player in good order: no key is stuck, the DSP answers at
once, and a flash sector is erased in half a millisecond. These switches take
that away, to see what a firmware does on a player that is not. All are off by
default, and off changes nothing. They are for the CDJ-2000 (`cdj2000-main`);
the board and DSP faults are ignored with a warning on the NXS profile. A value
that does not parse stops the board. Example, a deck whose flash needs 5 s for
an erase and whose power goes in the middle of one:

```
CDJ_FLASH_ERASE_MS=5000 python -m tools.cdj_main.boot_vm --cosim --firmware flash.bin ...
CDJ_FLASH_CUT=erase:0x3e0000:50 CDJ_FLASH_SAVE=$PWD/cut.bin python -m tools.cdj_main.boot_vm --cosim ...
CDJ_FLASH_WEAK=<the range the cut printed> python -m tools.cdj_main.boot_vm --cosim --firmware $PWD/cut.bin ...
```

**The board** (`emulator/qemu/cdj2000_faults.c`; each prints when it acts)

| variable | does |
|---|---|
| `CDJ_USB_STOP_HELD_S=S` | the USB STOP key's line (port I bit 1, active low) is held for the first S guest seconds. Unlike `CDJ_NO_PANEL`, which reads the same bit low for good and also stops the panel, the panel keeps sending |
| `CDJ_DSP_HINT_BUSY_S=[FROM:]TO` | the DSP's HINT line reads high ("no answer") from guest second FROM (0) to TO; TO < 0 is for good |
| `CDJ_DSP_HPI_HANG=1` | no DMA into the DSP's host port ever ends (DE stays, TE never comes); the CPU runs on |
| `CDJ_DSP_HPI_STALL=FIRST:COUNT:RELEASE` | DMA number FIRST into the host port, counted from power-on, and the COUNT - 1 after it (< 0: all) stop on a bus cycle whose ready never comes. The SDRAM shares that bus, so the CPU hangs at its next access to either; it then stands at `0xbb000000` with interrupts blocked while guest time and the GUI run on. FIRST 0: the DSP is dead from power-on. RELEASE 1: the DSP's RESET pin, low with the channel stopped, ends the cycle and the DSP boots again; 2: it ends the cycle, the DSP stays dead; 0: it does nothing. Wins over `CDJ_DSP_HPI_HANG` |
| `CDJ_DSP_RDY_ALWAYS=1` | a wait register of area 3 (CS3WCR) with IW = 0 changes nothing. Without it, IW = 0 takes the ready pin out, as the manual says: an access to a dead host port then ends by itself, reads give junk and writes are lost |
| `CDJ_DSP_BOOT_LOG=1` | logs the DSP's boot pins and RESET |

**MAIN's flash** (`patches/qemu-pflash-cfi02-faults.patch`). Any of these
switches puts the chip on its slow path: while it is busy, reads give the status
(DQ7 inverted, DQ6 toggling, DQ5 after a failure, DQ3 in an erase) and commands
are ignored.

| variable | does |
|---|---|
| `CDJ_FLASH_TIMING=typ\|max` | the data sheet's times, typical or longest: sector erase 0.7 s / 15 s, word program 11 us / 360 us. Before an erase the chip programs the whole sector to 0, which the erase time does not include |
| `CDJ_FLASH_ERASE_MS=N`, `CDJ_FLASH_PROGRAM_US=N` | a sector erase, a program command takes N, in the worn area |
| `CDJ_FLASH_ERASE_FAIL=hang\|dq5\|noop`, `CDJ_FLASH_PROGRAM_FAIL=...` | in the worn area the operation never ends; ends with DQ5 and waits for a reset command; or ends well with nothing done. With `dq5` an erase leaves the sector at 0, a program the word as it was |
| `CDJ_FLASH_SLOW_FROM=FROM[:TO]` | the worn area, as chip offsets. Default: the whole chip |
| `CDJ_FLASH_WEAK=FROM:TO[:PERMILLE[:SEED]]` | bits in that range read back differently from one read to the next, PERMILLE of them (repeatable). An erase that completes heals the sector |
| `CDJ_FLASH_CUT=erase:OFFSET[:PERCENT]`, `program:OFFSET[:PERCENT]`, `time:S` | the power goes PERCENT (50) of the way through the first erase of that sector or program of that word, or at guest second S. QEMU ends there |
| `CDJ_FLASH_SAVE=PATH` | writes the 4 MiB chip at the end of the run, or as the cut left it. Boot it with `--firmware`. The cut's log line prints the `CDJ_FLASH_WEAK` range to go with it |
| `CDJ_FLASH_LOG=1` | one line per erase and program run, with times |

**The GUI's flash** (`patches/20-gdb-17.2-cfi-faults.patch`, passed with
`--gui-env`): `BFIN_CFI_ERASE_MS`, `BFIN_CFI_PROGRAM_US`,
`BFIN_CFI_ERASE_FAIL=hang|dq5`, `BFIN_CFI_PROGRAM_FAIL=hang|dq5`,
`BFIN_CFI_CUT=erase:OFFSET|program:OFFSET`, the same ideas for the whole part.
The cut leaves the sector at 0 or the word half programmed, ends the simulator
and writes `BFIN_CFI_DUMP`.

Where the numbers come from, and what is not known:

- The chip on the MAIN board is not identified. The firmware never asks for its
  ID; its commands and its sector map (63 x 64 KB and 8 x 8 KB, top boot) are
  those of the Am29LV320DT class. The times above are that part's data sheet
  (AMD 23579, the S29AL032D sheet agrees), not a measurement of a deck.
- What a cut leaves in a sector is a guess that follows the order the data sheet
  gives: words programmed to 0 first, then more and more bits back at 1. The
  sheet only says that an interrupted operation has to be started again.
- That the SDRAM hangs with a stuck host-port cycle, and what an access gives
  with IW = 0, are read from the SH7764 manual (section 11, 11.4.14), not
  measured.
- A MAIN that polls for good (a stuck DMA, an erase that never ends) runs far
  slower than one that works: 7 to 18 s of wall clock per guest second with
  `--cosim`. The GUI shows its error at about 15 guest seconds, so give such a
  run `--seconds 420`.
- With `CDJ_DSP_CORE=c6727` the RESET pin does not restart the core, so
  RELEASE 1 is of use only with the behavioural DSP. A dead DSP may still raise
  its interrupt line.
- The GUI's first-stage loader in sector 0 is not emulated: `--gui-flash` starts
  from the boot stream at 0x10000, so a GUI flash that a cut has damaged shows
  whether the stream still parses, not what the loader would do.

### Who reads the stick (`CDJ_USB_XFER_LOG=1`)

`CDJ_USB_XFER_LOG=1` prints one line per mass-storage command on the USB
host, and a table per task when the machine exits:

```
cdj2000-usb: xfer t=37.136920..37.143877   6.957 ms rate   6.848 ms READ(10) lba 0x198e6 x8 4096 B status 0 task PlayerTASK sp 04fdee08 pc 0412d90c pr 0412dabe calls 0412e532,0412be28,0412f806,..04286892,04250cf0,0437bc38,04c06fa4,0428981e
cdj2000-usb: xfer task RdMngExeUSB_TASK           2613 commands   13480960 B busy   22.255 s rate   21.837 s
cdj2000-usb: xfer task PlayerTASK                  143 commands     499712 B busy    0.854 s rate    0.836 s
```

- `t=` is the guest time the CBW went on the wire and the time its CSW reached
  the pipe's buffer; the next figure is that span, `rate` the part
  `CDJ_USB_READ_BPS` added (0 without a rate).
- The op is the SCSI command; READ(10) and WRITE(10) give the first block and
  the block count, so a walk of the image's FAT names the file. The bytes are
  the CBW's length less the CSW's residue; `status` is the CSW's (1: check
  condition, e.g. the unit attention after a reset).
- `task` is the RTOS task whose stack holds r15 when the CPU writes the CBW
  into the FIFO. The stacks come from the application's task records in SDRAM,
  as for the stack report (`CDJ_REPORT=1`); `-` is no task: an interrupt stack,
  the loader, or no CPU at all (qtest). `pc` is the instruction that wrote the
  CBW's first word, `pr` the return register, `sp` r15, and `calls` the words
  from r15 to the top of the task's stack (2 KB without a task) that point
  just after a JSR, BSR or BSRF: the 3 nearest (the USB and file-system
  layers), `..` when some were left out, and the 5 outermost (the code that
  asked for the read). It is a stack scan, not an unwinder, so a stale return
  address in an unused slot can slip in.
- The task table adds up the commands, bytes, span and rate time of each task.
  One command is on the wire at a time (bulk-only), so the spans of all tasks
  add up to the time the stick was busy.
- Most reads of stock 4.33 are made by `RdMngExeUSB_TASK`, the read manager:
  the file API posts a request to its mailbox and waits, so for those the
  requester is not on the stack; the file (from the LBA) and the time tell it.
  Code that calls the file system itself (`TotalCnt_MainTASK`, `PlayerTASK`)
  shows up under its own name. Pages are read again whenever asked for: in
  one run with a slow stick `PlayerTASK` read one 4 KB page of
  `export.pdb` 37 times in 6 s, and the same pages by two other tasks.
- The model's own cost per command is about 0.1 ms on top of the rate (a 4 KB
  READ(10) at `CDJ_USB_READ_BPS=600000` takes 6.95 ms, 6.85 ms of it the
  rate's), so the stick's time is the rate's, as set: the port is high speed
  (service manual RRV3999, block diagram: "USB Full/High Speed I/F"; the
  driver sets HSE and QEMU's stick enumerates at high speed).

### Two CDJ-2000 decks on one Pro DJ Link

The `cdj2000-main` board has the SH7764 EtherC and an RTL8201CP PHY, so stock
4.33 brings its link up, negotiates a player number and sends Pro DJ Link
keep-alives, status and beat packets. `tools/cdj_main/link_hub.py` is the
segment: a hub that writes `link.pcap` (Wireshark), `events.jsonl` and
`summary.json`. With `--sync` it also holds every deck on one guest timeline
(`emulator/qemu/cdj2000_netsim.c`, the co-simulation's scheme applied to the
network): each frame carries MAIN's guest time and reaches the other decks one
latency later (`CDJ_NETSIM_QUANTUM_US`, 1000 by default), and no deck runs
ahead of what the others have promised.

```sh
H=runs/link/two; mkdir -p $H
cp -c runs/cards/aconcert/card.img $H/cardA.img     # a clone per deck
cp -c runs/cards/aconcert/card.img $H/cardB.img
python -m tools.cdj_main.link_hub --sync --decks 2 --listen unix:$PWD/$H/hub.sock $H &
python -m tools.cdj_main.cosim_scenario --card $H/cardA.img --playlist-row 4 \
    --out runs/cosim/deck-a --port 6380 --stop-after time --keep \
    --boot-arg=--link-hub=sync:unix:$PWD/$H/hub.sock --boot-arg=--link-mac=02:00:00:00:00:02 &
python -m tools.cdj_main.cosim_scenario --card $H/cardB.img --playlist-row 4 --track-row 1 \
    --out runs/cosim/deck-b --port 6580 --stop-after loaded --keep \
    --boot-arg=--link-hub=sync:unix:$PWD/$H/hub.sock --boot-arg=--link-mac=02:00:00:00:00:03 &
```

- `boot_vm --link-mac` gives each deck its own address (4.33 reads it from a
  flash record at 0x3f8000; a blank flash gives every deck 00:00:00:00:00:01).
- Deck A plays and sends beat packets (type 0x28, port 50001): beat in bar 1..4,
  126.00 BPM, about 480 ms apart, none skipped. Its TEMPO slider changes the
  pitch field. Deck B's MAIN fills the other player's table (0x04C13E00 +
  n x 208) from A's status, and its beat handler 0x042899DC runs for A's beats
  but stores them only when 0x04C0849C != 0, which stock 4.33 leaves at 0.
  Stock 4.33 has no SYNC or MASTER keys.
- **Working example (02.10.2026):** `scripts/two-decks.sh runs/qz-sync5 7200 7300` does the three commands above in one go
  (both cards cloned, hub, deck A to `time`, deck B to `loaded`, both kept). **OUT must be short and relative to the repo root**:
  the hub's unix socket lives under it and an absolute path from a deep home directory is "AF_UNIX path too long". Three runs on
  the shared build of 29.09 and on `build/qemu-te` (one of them with eight busy loops on the host) all reached PLAY on deck A and
  ran on; the "waited N s for the other players" hang reported on 02.10 did not reproduce, so it is not fixed, only not seen:
  if it comes back, note whether `OUT/b/qemu.err` still advances (`cdj2000-cosim: t=`), and the last `netsim: waited` line of
  both decks. The line is printed once per 5 s of wall clock a deck spends in `cdj2000_netsim.c`'s poll for the hub's promise.
  Deck B is cued, not playing: press PLAY on it with `panel_control --port <B+4> press 16.0 --hold-ms 100`.
  `CDJ_WATCH=04c0849c,04c084a4,04fdc510,04fdc514,04fdc518,04fdc530,04fdc544,04fdc608,07db33cc scripts/two-decks.sh ...` logs every
  write to the SYNC engine's words with the writer's pc (`cdj2000-watch:` lines in `OUT/b/qemu.err`).
- **A machine frozen at one guest time with 0 % CPU** is, in every case I could reproduce, a gdb client that attached to PORT+3 and left without `c` /
  `D`. `python -m tools.cdj_main.vm_resume PORT` resumes it; write probes as `with Rsp(PORT + 3) as stub:` (the exit detaches).
- **TEMPO slider through `panel_control analog`**: field 2 is the position and field 3 its centre; the tempo is recomputed when field 2 changes, so set
  the centre first (`a3=0x8000`) and then the position (`a2=0x4000` = -5 %, `a2=0xFFFF` = +10 %)..  Measured: position 0x4000 / 0xC000 with centre 0x8000 give -5.1 % / +5.1 %,
  position 0xFFFF gives +10 %; moving the centre alone after the position was driven changes nothing.
  Since the base panel frame starts the slider at its centre (bytes 4/5 and 6/7 = 0x8000, `cdj_panel_frame`), a deck needs no `analog` at all to be at 0 % with a pitch
  word of 0x100000 in its status packets (`+0x8C` / `+0x98`, byte 0x21 = player number); before, both words were 0 until the slider was driven, and the stock SYNC engine on a following
  deck (BPM x pitch) held it still.  Check on a two-deck run: read those words of the `type 0x0a` packets (port 50002) in `OUT/hub/link.pcap`.
- **Beat phase of one deck against another**: `python -m tools.cdj_main.beat_phase OUT/hub/link.pcap PLAYER_A PLAYER_B [--from S --to S --every S --json]` takes the
  type 0x28 beat packets (UDP 50001, byte 0x21 = player number) and, for every beat of B, the closest PRECEDING beat of A, in milliseconds (mean, min, max, sd), plus the signed
  offset to A's nearest beat (the first figure jumps by a period when B is slightly ahead).  A `--sync` hub (scripts/two-decks.sh) stamps guest time.  The player numbers are
  negotiated: in the two-deck stand deck A usually becomes player 2 and deck B player 1 (read the "players with beats" line).  Tests: tests/test_beat_phase.py (synthetic captures).
- SYNC probe of NEW FIRMWARE docs/38 step 0: the stock engine 0x04289AF4 follows another deck when, on the follower over gdb (PORT+3),
  `[0x04C0849C] = 1` (gate) and `[0x04C084A4]` = the other deck's PLAYER NUMBER (1..4; 0 and 0xFF switch it off; player numbers are negotiated, read byte 0x21 of the status
  packets). In 25 s it matches the other deck's tempo (rate = its actual BPM over the follower's own) and locks the beat phase to about 10 ms. Scripts:
  `runs/exp/sync_probe4.py OUT PORT_B SELECTOR [SECONDS] [ADDR=VALUE ...]` (e.g. `0x04C0849C=1`), `runs/exp/sync_follow.py OUT PORT_A PORT_B PLAYER_A` (changes deck A, prints B's rate and
  the beat-phase offset from `OUT/hub/link.pcap`). A selector equal to the follower's own number gives a rate of 0.
- **Peer power cycle (`tools/cdj_main/peer_power.py`).** `scripts/two-decks.sh` and `cosim_scenario` leave `boot_vm.pid` and
  `argv.json` in each deck's output directory. `python -m tools.cdj_main.peer_power off OUT/b` sends SIGKILL to that deck's
  whole process group: MAIN, the GUI simulator and the launcher stop on the spot, so no goodbye is sent, the guest closes no TCP
  connection (no FIN, no RST) and a request the other deck half sent to its NFS / dbserver is never answered. `on` starts the
  same deck again (same card image, `--link-mac`, ports, flags; cold boot) in `OUT/b-on1` and waits until it has announced
  itself on the hub, printing the player number it had and the one it takes; `cycle --gap S` does both. A `--sync` hub lets
  the deck that stays run on while the other is away, and gives the one that boots again an offset so that its clock starts at
  0 in the others' time (events `rejoin` in `events.jsonl`). The hub's end-of-life behaviour changes only after a deck has
  left mid-run: the deck that stays is then granted 200 ms past its own time instead of "never held again", because a grant
  cannot be taken back and a deck that boots again must be able to hold it. Not modelled: the PHY link going down on the
  other deck's side (the hub keeps every link up), and the real boot time.
- **Deck watchdog (`tools/cdj_main/deck_watchdog.py`).** `python -m tools.cdj_main.deck_watchdog --out OUT/a --port 7200
  --hub OUT/hub --mac 02:00:00:00:00:02 --probe-key 19.4` (add `--tick-word 0x04FC45EC`, the RTOS tick counter of 4.33, to read it with each pc sample) watches one deck for `--window` seconds (20) and says `running`,
  `gui_blocked` (MAIN still sends link frames / feeds the DSP, but the frame is static and the key probe changes nothing;
  `where` tells whether MAIN's GUI records stopped or the board stopped drawing), `main_stopped` (the machine runs, MAIN sends
  nothing), `machine_stopped` (QEMU paused or silent, or nothing moves; `waiting_on_hub` when the deck only waits for the
  other deck's promise) or `dead`. Signals: the census lines and the DSP event counter in `qemu.err`, the GUI frame file
  (`runs/tmp-PORT/vm-frame-PORT.ppm`), this deck's frames in `hub/link.pcap`, the HMP monitor (PORT+1) and MAIN's pc over the gdb
  stub (a few samples, each halts the guest for a moment and detaches). One summary line on stdout (or the JSON object with
  `--json`), always `OUT/watchdog.json`, exit status 0 / 1 / 2 / 3 / 4 in the order above. A paused deck shows a static
  screen, so a static frame alone is only called blocked when the GUI records have also stopped or a key probe fails.
  `scripts/peer-power.sh OUT PORT_A PORT_B` runs the whole scenario: A plays, B loads A's track over LINK and plays, B is
  cut and powered on, A is watched before, during and after.
  **Kept decks need `CDJ_NO_PARENT_WATCH=1`.** `cosim_scenario --keep` exits and leaves the machine to run on, but `boot_vm`
  polls its parent's pid (no lifeline pipe from a launcher that is not its own parent) and shuts the deck down with
  "launcher pipe closed"; every watchdog verdict is then `dead`. `two-decks.sh` and `peer-power.sh` export it. `peer_power on`
  needs nothing of its own: it starts `cosim_scenario --manual --keep`, which stays alive as long as the deck does, and it
  inherits the variable anyway. For a hand-started `--keep` deck, set it yourself (or use `nohup`).
  The watchdog does not need the HMP monitor: `boot_vm --frames` holds the only connection, so a silent monitor is read as
  "stuck" only when the gdb stub (which `--pc-samples` uses) is silent as well.
- `--replay CAPTURE.pcap` plays a real deck's traffic into the segment instead
  of a second emulated deck (`--replay-renumber 1:2` when the capture's player
  number collides with the emulated one). A recording cannot serve media, so
  LINK on the emulated deck ends in E-8309.
- The hub and `CDJ_NETSIM` use POSIX sockets and `poll()`, like `CDJ_COSIM`;
  on Windows `CDJ_NETSIM` refuses to start. The NXS machine keeps its own
  Ethernet (RTL8201FL) as before.

### A switch's faults on the segment

`tools/cdj_main/link_impair.py` is the `--sync` hub above with a rules file
(JSON, read again whenever it changes, so it can be edited while the stand
runs). A frame deck X sent at guest time t reaches each other deck at t plus a
delay, possibly twice or not at all, as through a busy or slow switch: delay
and jitter, loss, reordering (a delay longer than the next frame's gap), a
duplicate, a port that is not forwarding yet. A delay is never negative, so the
lock-step stays valid.

```sh
H=runs/link/impair; mkdir -p $H
cat > $H/rules.json <<'EOF'
{"rules": [
   {"from": 40, "to": 46, "src": "A", "port": 50002, "drop": 1.0},
   {"src": "any", "port": 50001, "delay_ms": [20, 120]},
   {"dst": "B", "from": 0, "to": 12, "drop": 1.0},
   {"src": "B", "port": 50002, "dup": 0.5}
 ]}
EOF
python -m tools.cdj_main.link_impair $H --decks 2 --listen unix:$PWD/$H/hub.sock --impair $H/rules.json &
# then the two decks exactly as above, with --link-hub=sync:unix:$PWD/$H/hub.sock
```

The example loses deck A's status for six guest seconds, makes every beat
packet 20..120 ms late (jittered), keeps B's port from forwarding for its first
12 s, and sends half of B's status packets twice.

- Rule fields, all optional: `from` / `to` (guest seconds of the sender's
  frame, `to` exclusive), `src` / `dst` (`A`, `B`, `C` by the MAC's last byte
  02 / 03 / 04, or `any`), `port` (50000..50002), `type` (the Pro DJ Link
  packet type at 0x0A, e.g. 40 beats, 10 status), `proto` (`tcp` / `udp`),
  `sport` / `dport` (any IPv4 TCP or UDP frame's own ports, so the dbserver and
  NFS replies from port 2049 can be hit too), `min_len` (frame length from, to
  leave a TCP stream's empty ACKs alone), `drop` (probability), `dup`
  (probability of one extra copy, `extra_ms` later, default 7), `delay_ms`
  (`[min, max]` uniform, or one number), `name` (for the counters).
- Every matching rule applies in order; a drop ends it. `--seed` fixes the
  draws. The counters per rule go to `impair.json` and `summary.json`; a
  rules file that does not parse leaves the last good rules in force and
  writes `rules-error` to `events.jsonl`.
- Tests: `tests/test_link_impair.py` (the rules, a reload, two decks on a real
  socket); no emulator needed.

**A deck switched off.** `{"off": "A"}` (optionally with `from` / `to`, no
other fields) is deck A powered off as the rest of the segment sees it: the
link of its switch port is down. Nothing A sends gets onto the wire, so its
keep-alives, status and beats stop, in `link.pcap` too; nothing reaches A, so
no ARP request for its IP is answered and no TCP or NFS request to it gets a
reply or a reset. Frames addressed to A still reach the other decks, as a
switch that has flushed A's MAC floods them. `events.jsonl` gets `port-down`
(and `port-up` when `to` passes) with the guest time of A's first frame lost,
which is the moment to measure the others' reaction from. A's emulator runs on
and stays in the lock-step, so the hub never stalls and `to` can bring the port
up again (a replug, not a cold boot).

```sh
echo '{"rules": []}' > $H/rules.json          # start, load A's track on B over LINK, play
echo '{"rules": [{"off": "A"}]}' > $H/rules.json    # A off from its next frame
grep port-down $H/events.jsonl
```

For a power cut with a cold boot afterwards, end the deck's process instead.
`{"off": "B", "to": 12}` is the link-down form of a late port (both directions
blocked); `{"dst": "B", "to": 12, "drop": 1.0}` blocks only what goes to B.

### Two NXS decks on one Pro DJ Link

The NXS board's EtherC and RTL8201FL take the same segment as the CDJ-2000's:
`nxs_vm --link-hub` connects them to a `link_hub` (or to anything else that
speaks QEMU's framed stream), and `--link-mac` gives each deck its own
address. Stock NXS 1.44 reads its MAC from the same flash record as 4.33
(the sector at 0x3f8000), so `--link-mac` writes it into a run-local copy of
the flash, and takes its link-local address from the MAC's last two bytes:
`02:43:44:10:01:01` is 169.254.1.1. A blank record gives every deck
00:00:00:00:00:01 and 169.254.0.1.

```sh
H=runs/link/nxs; mkdir -p $H
python -m tools.cdj_main.link_hub $H --listen unix:$PWD/$H/hub.sock &
python -m tools.cdj_main.nxs_vm runs/nxs-a --seconds 600 --lightweight \
    --link-hub unix:$PWD/$H/hub.sock --link-mac 02:43:44:10:01:01 &
python -m tools.cdj_main.nxs_vm runs/nxs-b --seconds 600 --lightweight \
    --link-hub unix:$PWD/$H/hub.sock --link-mac 02:43:44:10:02:02 &
```

- **Speed decides whether this works, and the measurements below need the
  series #33-#38.** With the synchronous DSP, the only mode before #36, MAIN
  is starved. It sends its DHCP discovers 38 s and 76 s apart, where a real
  NXS sends them 1 s and 2 s apart, and in 240 s sends no Pro DJ Link
  packet. With the DSP on its own thread (#36) and the launcher defaults of
  #38, each deck runs the start-up a real NXS 1.44 does:
  - three DHCP discovers (0, 1.35, 4.0 s)
  - three ARP probes for its address
  - three hellos (type 0x0a), about 400 ms apart
  - three each of the MAC, IP and number claims (0x00, 0x02, 0x04)
  - keep-alives (0x06) every 2.7 s, where a real deck sends them every 2.0 s

  That is about 0.74x real time (macOS arm64, two decks at about 190% CPU
  each).
- **The second deck takes the next free number on AUTO:** players 1 and 2.
  Each then sends the other its status (UDP 50002, type 0x0a, 284 bytes)
  four to five times a second. Neither ARPs for the other: a keep-alive
  carries its sender's MAC.
- **A Linux peer on the segment** (another emulator's NIC through a stream
  or dgram netdev) needs the EtherC to pad its short frames: its ARP
  replies are 42 bytes.

### Real CDJ-2000 decks and ShowKontrol

A real CDJ-2000 on 4.34 (a stock 4.33 deck has not been tried) unicasts its status (UDP 50002) only to the peers it
took from keep-alives, and it does not take ShowKontrol (R27 announces itself
as device 177 or 190): the decks' keep-alive peer count (byte 0x30) stays at
the number of players, and ShowKontrol says no status packets arrive. A
keep-alive with a low device number from the same machine is taken, and the
status then reaches ShowKontrol too (players OK, track, BPM; 26.10.2026):

```sh
python -m tools.cdj_main.link_keepalive                 # the one 169.254.x.x interface, device 5
python -m tools.cdj_main.link_keepalive --iface en24 --device 6
python -m tools.cdj_main.link_keepalive --ip 169.254.250.8 --mac 00:e0:4c:27:26:98   # where there is no ifconfig
```

Leave it running next to ShowKontrol; it prints each device it hears with the
count that device announces (3 with two players means this one is taken).
Ctrl-C or `kill` stops it. A deck forgets a sender whose keep-alives stop
arriving (a Wi-Fi bridge that dropped every other one made a deck stop sending
status for 16 s and then drop its loaded track), so keep this on a wired link. With status flowing, ShowKontrol still opened
no TCP connection to the decks, so it does not ask a CDJ-2000 for metadata or
waveforms.

## USB-B: a computer on the rear socket (CDJ-2000)

The type-B socket's controller is a Renesas M66291GP. The register window, the
VBUS bit and the enable-and-poll that decides `E-7020` are LycheeAPPF's
(`cdj2000_usb.c`); the chip itself, the host interface and the host are
RaftTone's (`cdj2000_usb_model.c`, `tools/cdj_main/usbb_host.py`), written from
the M66291GP/HP data sheet (Rev.1.11). The loopback UDP host follows the idea in
Stijn Jacobs' NXS model (`CDJ_USBF_HOST`) and P2GR's HID relay on it
(cdj-nxs2-qemu PR #15); the framing, documented at the top of `cdj2000_usb.c`,
is different, because here the model is the device and the host is outside.

```sh
# the deck (MAIN only is enough to enumerate); one QEMU at a time
CDJ_USBB_HOST=5990 build/qemu/build/qemu-system-sh4 -M cdj2000-main \
  -bios firmware/main-firmware.bin -display none -no-reboot \
  -serial null -serial null -serial null -monitor none -nodefaults

# the computer: plugs in, resets, GET_DESCRIPTOR, SET_ADDRESS,
# SET_CONFIGURATION, the HID report descriptor, then polls the HID IN endpoint
python -m tools.cdj_main.usbb_host --port 5990 --reports 3 --json
```

`CDJ_USBB_HOST=<port>` makes the emulator listen on UDP 127.0.0.1:<port> and
starts with no cable (VBUS low); `CDJ_USB_VBUS=1` still means a cable at power
up, and `CDJ_USB_ABSENT=1` is the machine before the chip existed (`E-7020`).
`CDJ_USB_TRACE=1` logs every register access, `CDJ_USBB_TRACE=1` the host's
transactions (`=all` adds the NAKed polls). The chip's INT0 reaches the SH7763 as
irq 0x7e (INTEVT 0xfc0), bit 19 of the second INTC2 status word.

HID reports need the whole deck, not MAIN alone. MAIN starts its HID IN client
only after the player's mode logic has switched to PC control mode, which the
LINK key does once USB-B is connected: the GUI shows `CONTROL MODE (HID
ADVANCED)` / `USB MIDI` / `PUSH TO CONNECT.`, and the encoder push connects.
With the Blackfin simulator and `packets/` in place (BUILD.md, RUNNING.md
above):

```sh
export CDJ_QEMU=$PWD/build/qemu/build/qemu-system-sh4
CDJ_USBB_HOST=5990 CDJ_INPUT_PORT=5984 python -m tools.cdj_main.boot_vm \
  --seconds 420 --frames runs/usbb/frames --frame-every 15 &
python -m tools.cdj_main.usbb_host --port 5990 --reports 20 --seconds 300 &
# once the GUI is up (about 100 s):
python -m tools.cdj_main.panel_control --port 5984 press link --ack
python -m tools.cdj_main.panel_control --port 5984 press 17.0 --ack   # encoder push
# still `PUSH TO CONNECT.` ten seconds later?  push again
```

Measured on 2026-10-16 with stock 4.33: after LINK the host receives 20 byte
reports on EP5 (0x85) and three MIDI packets on EP3 (0x83); after the encoder
push the display shows `PC` with the deck-to-laptop link, and jog and button
presses change the reports.

On Windows (same day, Sep-6 Blackfin simulator) the reports began with the push
that connected, the moment MAIN enabled EP5's BRDY; before it MAIN only re-arms
EP4 (HID OUT) about ten times a second. One push was not always enough: with
LINK at 110 s and the push at 138 s, the first push connected in one run of
four, a second push 23 s later connected in the run that tried one, and with
the cable plugged in at 90 s LINK opened the `CONTROL MODE` / `USB MIDI` menu,
so the first push only selected CONTROL MODE. Once connected: 344 to 449
reports and 7 to 9 MIDI packets in about 70 s.

What it shows: the deck connects (TrON high) only after it has seen VBUS, the
descriptors read, `SET_CONFIGURATION` runs, the HID report descriptor reads,
MAIN's device-status entry for the USB function stays 1 (no `E-7020`), and with
the whole deck the HID IN reports flow.
Not modelled: SOF and isochronous delivery, DMA ports, DATA0/DATA1 toggling,
timing. Tests: `tests/test_usb_m66291.py` (the chip alone),
`tests/test_usbb_host.py` (the host against a stand-in), and
`tests/test_usbb_firmware.py` (the real MAIN, skipped without firmware and a
built emulator).

### A DJ program's side: `hid_host` (descriptor, handshake, reports, bridge)

`tools/cdj_main/hid_host.py` is a host that does what rekordbox, Traktor, Serato or
djay do once the deck is in CONTROL MODE, on top of `usbb_host` (same
`CDJ_USBB_HOST` port):

```sh
python -m tools.cdj_main.hid_host --port 5990 --seconds 120 --jsonl runs/hid.jsonl
# with the deck's panel channel, press keys and watch the reports change:
CDJ_INPUT_PORT=5984 ...   # on the emulator side, as above
python -m tools.cdj_main.hid_host --port 5990 --panel-port 5984 \
  --press link@100 --press 17.0@110 --press 16.1@140:300 --seconds 170
```

* It prints the VID/PID, the endpoints, the HID report descriptor (hex and decoded:
  report sizes and usages).
* Stock identity (08E4:014A): no handshake; the 20-byte input report is read as it
  comes and every change is printed byte by byte with the bits set (`+`) and
  cleared (`-`). The USB-MIDI endpoint's SysEx replies are printed too.
* NXS2 identity (2B73:0005): the handshake runs by itself (deck
  0x11, host 0x12, deck 0x13 with its HashA checked against the public recipe,
  host 0x14, deck 0x15) and an all-zero report goes out every 0.4 s from the 0x12
  on. `--handshake off|on` overrides the choice by identity.
* Output reports: `--out HEX` once (after the ack when there is a handshake);
  `--play FILE --rate 125` sends a file of back-to-back 64-byte records (`--record N`
  for another size) at a steady rate, after the ack. The file is read as data.
* `--jsonl FILE` logs every report with its time; `--json` prints a summary.
* `--bridge uhid` (Linux only, needs /dev/uhid): the deck becomes a HID device of
  that computer with its own descriptor and VID/PID; its input reports are passed
  on, and what the computer writes goes to the deck's OUT endpoint.

What works where: everything but `--bridge` is plain sockets (Linux, macOS,
Windows). A virtual HID device needs a kernel driver, which only Linux has built
in (`/dev/uhid`); on macOS a DriverKit extension or an Apple-granted entitlement is
needed, on Windows a Virtual HID Framework driver (or USB/IP, as in P2GR's
`usbip_server.py` in cdj-nxs2-qemu). Neither is done here, and the bridge was not
run against a kernel (the framing and the event numbers are checked against
linux/uhid.h and the host tests).

Credit: the handshake host and the UHID bridge follow P2GR's HID mode in Stijn
Jacobs' CDJ-2000NXS2 emulator (cdj-nxs2-qemu PR #15, with two fixes by RaftTone:
the descriptor request with bmRequestType 0x81, handshake reports named by byte 6);
the frame layout and the hash recipe are Nikolaus Einhauser's (swiftb0y,
CDJHidProtocol). Tests: `tests/test_hid_host.py` (stand-in decks, no QEMU).

## One QEMU at a time

Run QEMU serially. Several TCG instances distort the timing races this firmware
depends on, and a distorted race is a void measurement. The runners use fixed
ports and take no lock, so an orphaned process either fails the next run or --
worse -- talks to it. `tools/cdj_main/procs.py` cleans up; it exists because
fourteen orphaned simulators were once found at once.
