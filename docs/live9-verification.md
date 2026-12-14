# Live 9 verification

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
