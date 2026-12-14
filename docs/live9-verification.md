# Live 9 verification

## Third-party plug-in checks with 1.11.0-live9

Codex used the configured Live 9 profile in a stopped, disposable Live 9.7.7 Set on Windows. Only new test tracks were used. Live’s Preferences handled the VST rescan. MCP handled device discovery, loading, switching, automation and verification. The audio engine was off. These checks measured control state without auditioning audio or testing DSP output.

### UAD factory programs and automation

All five 64-bit VST effects loaded by browser URI after Simpler on one muted, disarmed track. The test switched each plug-in to a factory program and back twice. The second pass used one-result searches and the fresh edit key returned by each switch. Changing programs altered exposed controls on every device. After restoring the starting programs, all 86 exposed values, including the five device switches, matched their starting values exactly. An attempt to reuse a stale RealVerb-Pro key was rejected.

| Effect | Programs | Starting program | Program tested | Automated control | Raw values at beats 1, 3, 5 and 7 |
|---|---:|---|---|---|---|
| UA 1176LN Legacy | 26 | Default | Bass Limiter | Attack | 0.20, 0.35, 0.60, 0.45 |
| Teletronix LA-2A Legacy | 6 | Init 1 | Drum Overhead Smacker | Peak Reduct | 0.31, 0.54, 0.45, 0.35 |
| Pultec EQP-1A Legacy | 32 | Default | Congas-Punch & Presence | HF Boost | 0.07, 0.17, 0.23, 0.14 |
| Precision Delay Mod | 32 | Default | Ali Shaheed Muhammad-80s | Mix | 0.12, 0.18, 0.44, 0.10 |
| RealVerb-Pro | 31 | Big Bright Hall | Acoustic Guitar | Wet/Dry Mix | 0.15, 0.30, 0.55, 0.21 |

Each control was first changed and restored directly. One `automate_section` commit then wrote five envelopes to a new eight-beat Session MIDI clip. Both `verify_production` and separate `get_clip_automation` reads confirmed all 20 step midpoints, including after the second preset round trip and after removing the temporary test folder from Live’s browser. Live can require overwrite confirmation even on a fresh clip. A flat sample alone cannot establish that an existing curve is safe to replace.

The Set remained open and unsaved. Reloading a factory program can discard custom edits. These results do not establish that a preset change preserves an edited patch, that a saved Set will reopen with missing plug-ins, or that all VSTs have program banks.

### Signalizer and automated checks

| Real plug-in check | Result |
|---|---|
| Signalizer x64 | Loaded two instances, one by browser URI on a muted audio track and one by exact path after Simpler on a muted MIDI track. Live identified the VST as a plug-in device. |
| Signalizer parameters | Live exposed only Device On. Static off and on edits succeeded. A Session clip alternated on, off, on and off. Separate readback matched all four values at beats 1, 3, 5 and 7. This covers bypass automation only. |
| Signalizer programs | Live returned one unnamed slot. Selecting that same index left it unchanged. The server now flags a single slot as unavailable for switching and omits the edit key. |

**Automated coverage** included 635 passing tests and two separate Python 2.7.18 checks with a simulated Live host. A real MCP client connected over stdio to the server, which contacted the simulated Remote Script over loopback. It selected a Unicode program name, rejected an outdated selection and restored the starting program. Tests also cover a program change during search, an unexpected name, a changed device and a readback timeout. An uncertain selection is never replayed automatically.

**Tool counts** were measured via MCP registration with SDK 1.30.0 and `o200k_base`. The upstream [b13266a](https://github.com/ahujasid/ableton-mcp/tree/b13266a772236970ee9b8b7610cbaae58e11863f) catalog had 64 names and 12,187 tokens. The optional full profile had the same 64 names and 12,195 tokens. The configured Live 9 profile had 45 names and 5,790 tokens. These are compact JSON tool definitions with null fields excluded. See the [offline comparison](../README.md#comparing-tool-counts) to repeat the local counts.

## Production update 1.11.0-live9

**Real Live 9.7.7 on Windows** — The installed Control Surface reported 1.11.0 and Python 2.7.12. Its file matched the checkout. Codex used the project’s `ableton9` MCP server for all Live reads, edits and playback tests. The starting Set had four empty tracks. Tests used new tracks only. No mouse, keyboard or window automation was used.

| Test in the disposable Set | Observed result |
|---|---|
| Instrument creation and sound design | Loaded Analog with Chorus and Reverb, a British Vintage kit with 32 populated pads, a Tension guitar with Phaser and Ping Pong Delay, and an electric bass. Verified device controls, volume, panning and sends. Browsed nested racks, read EQ Eight and adjusted a hi-hat chain. |
| MIDI performance | Wrote 69 notes across four tracks, humanized keys, guitar, bass and drums, then checked the resulting performances. Guitar gaps dropped from eight to four. A separate variation had 72 notes. Copied drum notes, changed hat velocities, appended four tambourine hits and confirmed the source notes stayed intact. |
| Automation | Verified 18 step midpoints across seven Session envelopes, including two devices with the same Dry/Wet parameter name, pan and a return send. Verified two more on the drum variation. The source send curve kept its original sampled values. Previews now distinguish device paths and parameter indices. |
| Playback | Copied all four original clips onto fresh Arrangement tracks at beat zero. With ASIO active, the beat advanced and all four tracks and master returned nonzero meters during separate Arrangement and Session runs. All four Session clip flags were playing after a scene launch. Stopped playback and restored Arrangement playback through MCP. |
| Disabled audio | With no output device, Live acknowledged Play but stayed at beat zero. The updated server flagged a stationary clock. A stopped seek also failed readback and reported rollback. Check the audio driver before assuming that a Play response means sound. |
| Edit guards | A changed Phaser value invalidated a preview. The server rejected a stale append key and occupied Session slots. Starting playback between bass preflight and the edit blocked the write. All eight original bass notes were intact before a fresh stopped edit succeeded. Live automatically armed newly loaded tracks, so the mixer now offers explicit stopped-only disarming. |
| Routing and sampling | Created a muted audio track, set No Input, verified a level in dB and changed Utility gain. A separate muted MIDI track loaded a factory Simpler preset. Read its sample markers, changed retrigger and restored it. |
| Checkpoints | Verified stopped Session JSON captures before and after work. The final file held 10 tracks, 9 MIDI clips including an empty test clip, 141 notes and zero reported omissions. Fresh MCP reads independently matched the file's pitch, start, duration, velocity and mute fields for every note. |
| Browser and plug-ins | Discovered a third-party VST and found a drum sample. Live accepted preview and stop requests for the sample. Both program lookup and selection reported unsupported on a device without programs. |

**Limits** — These meter tests demonstrate internal signal. They do not establish speaker output or musical quality. The disposable Set was left stopped without a native save. Live 9 cannot enumerate the timeline here, so playback confirms activity but does not certify identical Arrangement notes or automation curves. No private plug-in window was opened, no actual third-party program was switched, and the sample preview was requested while audio was disabled. Follow the [repeatable checks](production-audit.md#repeatable-checks-in-live-977) for your own setup.

**Earlier compatibility check** — A Codex client used the project’s server to inspect a 15-track Set. Live was running its cached 1.10.0 script with Python 2.7.12. The server identified the old script, limited this connection to inspection and previews, and withheld all five new commit tokens. The running Set was left alone.

- Verified track flags, targeted device lookups, cold and warm browser search, four-track performance analysis, note counts, routing and two sampled automation points.
- Compared the active Session against a separately saved local .als file. All 5,785 MIDI notes in 64 selected clips matched the corresponding saved timeline clips across pitch, beat position, duration, velocity and mute status. This test covers only the selected placements and MIDI fields.
- Previewed an instrument track, an existing sound edit, a two-track section, a performance change and a Session automation edit. The playhead was stationary and meters were zero. These checks do not establish audible playback.

**Automated tests** — 626 tests passed on Windows. A separate CPython 2.7.18 loopback smoke test exercised 11 commands including UTF-8, stale targets, strict snapshots, framed errors, port recovery and shutdown. The Python 3 stdio test executed a two-track commit, appended a note, rejected a stale key, verified seven notes and checked a Unicode checkpoint in an isolated directory. A second Codex connection to the installed script on a private test port ran the documented two-track example on fake tracks, verified 24 notes and recorded each step. No actual Live port or music files are used for these simulated tests.

Run the optional tests with a local test interpreter. Live's bundled interpreter is separate.

```powershell
python -m pytest -q
& C:\Python27\python.exe -B tests\py27_bridge_smoke.py
.\.live9\Scripts\python.exe -B tests\py27_stdio_smoke.py C:\Python27\python.exe
```

### Measured costs

These are text tokens measured with tiktoken 0.14.0 and `o200k_base`. The catalog uses compact JSON with SDK 1.30.0. The other rows count one returned MCP text block per call, excluding arguments and protocol framing.

| Measurement | Result |
|---|---|
| Catalog before and after | 5,521 tokens for 37 tools and 5,785 for 45 tools. Redundant schema titles and null defaults were removed. |
| Overview of 15 tracks | 268 tokens including the Session count label and active mute, solo and arm flags where present. |
| Synth control search | 199 tokens with ranges and edit information, 69 with `brief=true`. |
| Kit search | 38 tokens cold or warm. One pair on the same connection took 875 ms and 219 ms. |
| Four-track phrasing report | 109 tokens. |
| Four-track verification including routing and two envelope samples | 235 tokens. No full snapshot required. |

A simulated two-device patch with volume, pan, mute and one send used six bridge requests for the preview and nine to commit, down from seven and fourteen in the first implementation. Moving the final control checks onto Live's write callback removed redundant requests. Some multi-track operations still need more internal checks than a series of unguarded edits. The assistant sends the musical plan once and receives compact results.

The previous receiver repeatedly decoded an incomplete response. Replaying a captured 2,043,743-byte response in 8 KiB chunks took a median 4,245 ms in the earlier audit. With the negotiated newline boundary, separate repeat runs gave medians of 43.5 and 68.1 ms, including JSON parsing. The legacy response path took 169.7 and 249.8 ms. This isolates local parsing and excludes Live callback time, sockets and file writes. Results vary with machine load.

## Checkpoints and browser fixes in 1.10.1-live9

The 37-tool server passed **480 automated tests** on Windows, plus the separate CPython 2.7.18 loopback check with a simulated host. The tool definitions use **5,521 tokens** with SDK 1.30.0 and `o200k_base`, about 55% fewer than the upstream 12,187. The installed script matched the checkout. Codex read a simulated Set and found a kit through a non-folder browser root with that installed script on an isolated port. The actual Live process still had 1.10.0 loaded during the following tests.

| Real Live 9.7.7 check | Result and limits |
|---|---|
| Connection and browsing | Codex read the running version, transport and 11 tracks. The older browser search missed a kit because the root reported it was not a folder. The bounded fallback found the kit in Live. Check nested searches after reloading the new script. |
| Composition and sound | Added seven tracks in a disposable copy, mapped two stock kits, loaded stock instruments and effects, changed patches and rack settings, wrote multi-section parts, copied and transformed a variation and checked notes. The Session snapshot included two alternate clips. |
| Envelopes and Arrangement | Verified 519 step midpoints in 62 Session envelopes. Live accepted 56 timeline copies from Session clips containing 5,337 notes. During playback the guitar phaser and flanger mixes, bass amp mix, pad filter and percussion pan all changed with the written steps. A short guitar delay throw moved from 7% to 38% and back to 7%. This host cannot list Arrangement clips directly. The complete saved timeline still needs a separate file check. |
| Session checkpoint | The new MCP command wrote and verified local JSON with 11 tracks, 58 Session clips and 5,569 notes. It leaves the native Save operation to Live. |
| Transport | Some exact seeks failed readback while stopped. Positions 0.001 beats later worked in a test case. A failed verification triggers rollback. The server never silently moves to an approximate position. |
| Audio | Once ASIO was available, read-only MCP polling saw the playhead advance through 4/4 and 7/4, with nonzero output on the reference, all seven new tracks and the master at their respective entries. This checks internal signal. Speaker output, mix balance and third-party instrument programs remain unverified. |

## Expanded profile 1.10.0-live9

The 36-tool profile passed **475 automated tests** on Windows, including the optional audio suites. A Python 2.7.18 loopback test with a simulated host covered a busy port, split UTF-8, coalesced commands, note tuples and shutdown. Codex Desktop called the updated tools on a saved Live 9 file and on an isolated simulated host. The running older Control Surface had failed to bind its port during a Set change. The updated listener still needs a real Set-switch test. See the [production audit](production-audit.md) for the checks to repeat.

Using the same SDK 1.30.0 catalog measurement and `o200k_base`, the expanded catalog costs **5,455 tokens** across 36 tools, up from 2,004 for the first 19 and about 55% below the 12,187-token upstream catalog. The new parameter response includes edit IDs and automation state, so its cost differs from the historical table below.

On a simulated track and slot at index 0, a 16-beat pattern with lanes `{"36":"X...x...","38":"....X..g","42":"xgxx"}` produced 96 notes. The preview arguments, preview response, commit arguments and confirmation totaled **255 tokens** (38 + 145 + 53 + 19). Sending just the same 96 explicit four-field note rows and target took **1,167 tokens**. Both measurements use compact JSON and exclude MCP framing.

## Previous real application checks with 1.9.2-live9

The Windows executable and the Control Surface both identified **Live 9 Suite 9.7.7**. The executable was 64-bit and the running script reported **Python 2.7.12**. The external Python 3.12.16 environment used the locked MCP SDK 1.29.0. The checks used disposable Sets in Session and Arrangement on Windows 10 Pro. No personal music files are required.

| Check | Observed result |
|---|---|
| Install, load and restart | The source and installed file matched byte for byte. Live listed AbletonMCP, started a loopback listener on port 9877, disconnected on shutdown and reloaded the saved selection on startup. |
| MCP client and Set changes | A Python MCP client launched the exact generated stdio command, listed 19 tools and read a four-track Set. A live client also followed a six-track to four-track Set change through a connection reset. |
| Tracks and clips | Created a MIDI track with a two-bar clip in one edit. Read back the accented track name Café Keys. Created and renamed an audio track. Named the clip Velvet steps. |
| Notes | Sent 16 notes in one call. Read every pitch, start, duration and velocity back. Changed the second velocity and final duration in one edit and verified both. |
| Browser and device controls | Listed Instruments, loaded Operator by URI, searched Audio Effects, and loaded Utility. Also tested an exact path. Located Transpose at index 2 of 195, set it to +2 semitones and read it back. |
| Mixer and transport | Set 104 BPM, reduced track volume and panned left. Fired and stopped the Session clip, started and stopped transport, and verified playing flags and nonzero stereo output meters. These checks establish signal inside Live. They do not assess speaker output or sound quality. |
| Arrangement | Copied the Session clip to beat zero and confirmed it on the timeline. Switched views, sought while stopped, returned to Arrangement playback, and created and read back locator 1 at beat 8. |
| Host limits | Live reported no Arrangement clip collection and no audio-file clip creation method. It rejected assigning a locator name. The script keeps the system label and reports that limitation. |

Only this Live version and the tested stock devices are verified. Third-party plug-ins, very large projects, alternate audio drivers and the optional full profile need their own checks. The native installation is the supported path here. A container has its own loopback interface and the Docker build was not tested.

## Previous payload sizes with 1.9.2-live9

Measured with tiktoken 0.14.0 and `o200k_base`. Numbers are tokens, not estimated from bytes. The example Set had six tracks, a 16-note clip and Operator. The tool catalogs were measured with the same SDK (1.30.0 in the development environment) using compact JSON arrays of MCP tool definitions with null fields excluded. The original catalog came from upstream commit `b13266a`.

| Operation | Upstream format | Compact profile |
|---|---:|---:|
| Tool definitions | 12,187 (64 tools) | 2,004 (19 tools) |
| Current Set | 193 | 31 |
| One MIDI track | 443 | 53 |
| All 16 notes, including the edit key in compact mode | 792 | 327 |
| Arguments for a 16-note batch write | 383 | 239 |
| Inspect the first page of Operator controls | 13,865 (all 195) | 327 (first 12) |
| Inspect Transpose | 13,865 (all 195) | 56 (one) |

The read comparison uses the same running Live bridge on both sides. The baseline applies the original four tools’ indented JSON formatting to their full command results. The fork returns a single compact JSON text block with fewer fields by default. These are payload measurements, excluding transport envelopes, chat history and model output. The parameter savings include asking for fewer controls. The note argument comparison encodes the same musical events both ways without sending another edit. Float values, names, edit keys and tool schemas can change the counts.

## Repeatable checks

From a checkout with uv available, run the following in PowerShell. Keep development dependencies in a separate environment. You may substitute the local `.\.tools\uv.exe` for `uv`.

```powershell
uv venv --python 3.12 .venv
uv pip install --python .venv\Scripts\python.exe -e ".[analysis]" pytest pyloudnorm tiktoken
.\.venv\Scripts\python.exe -m pytest -q
```

The Windows run passed **383 tests** including optional audio suites. These tests use simulated host objects. A separate `python2.7 -B tests/py27_bridge_smoke.py` run on CPython 2.7.18 used real loopback sockets and a stub host for split UTF-8, coalesced commands, legacy note tuples and cleanup. Installing Python 2 separately is unnecessary for normal use.

To reproduce payload measurements on a disposable Set, put a short MIDI clip in slot 0 and Operator at device 0 on track index 4. Replace the index if necessary. The second command reads the entire device and clip once for comparison. It prints counts only.

```powershell
.\.live9\Scripts\python.exe -I tools\check_live9.py
.\.venv\Scripts\python.exe -I tools\measure_live9.py 4 --clip 0 --device 0
```

To repeat the real music check, open a new Set, confirm it is empty, and try the first prompt in the [README](../README.md). Confirm that the clip plays and the mixer meters move. Ask for the note edit, inspect the piano roll, then stop playback. Keep the Set separate from existing projects.
