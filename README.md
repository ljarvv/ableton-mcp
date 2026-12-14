# Ableton MCP for Live 9

Make music in Live from a local MCP client. This fork of [Siddharth Ahuja’s Ableton MCP](https://github.com/ahujasid/ableton-mcp) retains the original [MIT license](LICENSE) and the upstream TCP bridge. The default profile offers 45 music tools. It needs no API key, Supabase account, recorder, audio analysis library or Max for Live.

**Target system** — Windows 10 Pro with Ableton Live 9 Suite 9.7.7, 64-bit, Python 2.7.12 inside Live and Python 3.12 outside. Codex tested all eight new production tools over MCP in a disposable Set, including a four-part band with Session and Arrangement playback. The [verification record](docs/live9-verification.md) covers results and limitations. Other Live editions, patch versions and platforms have not been tested.

## Install on Windows

1. Save your work and close Live. Download [the Live 9 branch ZIP](https://github.com/ljarvv/ableton-mcp/archive/refs/heads/codex/live9-compat.zip) and extract it to a permanent, writable folder. If you already have this checkout, use it. The branch is **codex/live9-compat**. Test edits in a disposable Set first.
2. Install [uv](https://docs.astral.sh/uv/getting-started/installation/) if needed. In PowerShell, run `winget install --id astral-sh.uv -e`, then reopen PowerShell. Skip this step if the folder already contains `.tools\uv.exe`.
3. Double-click **Setup-Live9.cmd**. It installs a private Python 3.12 environment in `.live9`, installs this checkout using the locked dependencies, copies the Control Surface, and writes client settings. It backs up any replaced script and cached bytecode. It leaves an identical installation alone.
4. Open Live and press **Ctrl+,**. Choose **Link MIDI**. Pick **AbletonMCP** in an empty **Control Surface** row. Leave its **Input** and **Output** at **None**. Keep existing hardware controllers in their own rows.
5. Reopen your MCP client. In Codex, open this folder as a trusted project and start a new chat. For another client, use the settings below. Start with a new Set and ask “What tempo is this Set, and which tracks are empty? Don’t change anything.”

For a quick read-only connection test, open PowerShell in the checkout and run

```powershell
.\.live9\Scripts\python.exe -I tools\check_live9.py
```

Expect 45 tools, Remote Script **1.11.0-live9**, the Live and Python versions, and a short Set summary. This checks the stdio client, the installed server and the active Live instance. If Live still has 1.10.0, 1.10.1 or 1.9.2 loaded, the new server limits access to inspection and supported previews. Save your work and restart Live to load an installed update. If the versions still differ, close Live, run setup again and reopen Live and the MCP client.

### Saving your work

Use **Ctrl+S in Live** to save the current Set, or **Ctrl+Shift+S** to start an independent copy. The [Live 9 Song interface](https://midiremotescripts.structure-void.com/reference/live9/Live.Song.runtime/) has no documented native Save command. The MCP server never sends keyboard shortcuts.

For a second, local record while stopped, ask for `save_checkpoint`. Keep your hands off the controls during capture. The script splits work across Live callbacks, checks the Set and clip identities, and refuses a failed MIDI read. Each call writes and checks a new JSON file under `~/Documents/Ableton MCP Checkpoints`. The file may contain local sample paths. Keep it private.

- **checked** means the snapshot read Session data, MIDI within the inspected clip range, mixer settings and exposed parameters without reported omissions. **partial** lists omissions. **unverified** means an older script could not check completeness. Incomplete captures have a warning in the filename. None of these statuses means Live saved your song.
- For out-of-range notes, audio, hidden plug-in state, complete curves and the timeline, save in Live. A checkpoint cannot be opened as an .als file. Live 9 does not expose a reliable unsaved-changes flag here.
- After saving, `saved_arrangement` reads the specified local .als file and reports its modification time. For example, `compare=[[2,0,16]]` checks MIDI from Session track 2, slot 0 against the saved clip starting at beat 16 on track 2. It compares pitches, beat positions, lengths, velocities and mute states. This checks the selected MIDI only. Verify that the file and open Set belong together.

### Client settings

Setup creates **ableton9.mcp.json** with the correct absolute path. Merge its `ableton9` entry into the client's existing `mcpServers` object. Keep the other servers. Here is an example if the checkout is in `C:\Music\Ableton9`.

```json
{
  "mcpServers": {
    "ableton9": {
      "command": "C:\\Music\\Ableton9\\.live9\\Scripts\\python.exe",
      "args": ["-I", "-m", "MCP_Server.live9"]
    }
  }
}
```

For [Codex](https://developers.openai.com/codex/mcp/), setup creates a project-only `.codex/config.toml` if none exists. If you already have a project configuration, merge the generated **ableton9.codex.toml** section into it. No global settings are necessary. These machine-specific files stay out of Git.

```toml
[mcp_servers.ableton9]
command = "C:\\Music\\Ableton9\\.live9\\Scripts\\python.exe"
args = ["-I", "-m", "MCP_Server.live9"]
```

Use one client at a time to avoid conflicting edits. The isolated interpreter imports this editable checkout even when the client starts in another folder. A generic `uvx ableton-mcp` command would fetch the original package.

### Comparing tool counts

The configured server exposes **45 Live 9 tools**. The [upstream version used for this fork](https://github.com/ahujasid/ableton-mcp/tree/b13266a772236970ee9b8b7610cbaae58e11863f) registered **64**. The optional full profile in this checkout retains all 64 upstream tool names. These are two alternative catalogs for one local Live bridge. The Live 9 profile groups related commands such as play and stop, adds production tools and leaves out recording, analytics and some newer Live functions. Having a name in the full catalog does not establish Live 9 support.

To compare both catalogs offline, run `.\.live9\Scripts\python.exe -I tools\measure_live9.py --catalog-only` in the checkout. It reports UTF-8 bytes by default, or tokens if the optional development tokenizer is available.

## Try these prompts

- “In my disposable Set, find an analog keyboard and a vintage kit. Preview a quiet two-bar groove with loose hats and gently rolled minor ninths on two new tracks. Show me the plan before writing anything.”
- “Compare the guitar and bass phrasing in slot 0. Preview a smoother guitar take with a little timing variation. Keep the bass unchanged.”
- “On my test keyboard track, preview adding Chorus. After I approve, automate its wet level across two bars and verify the steps, notes, mute state and routing. Stay in Session.”

- “Read the Set and my drum pad names. Preview a 7/8 pattern grouped 3+2+2 with a ghost snare and loose hats. Wait for me before writing it.”
- “Give me a glassy D Dorian arpeggio that feels like a skipping record. Use an available synth on a new track. Show two different rhythms, then write my choice in an empty slot.”
- “Make a copy of the groove. Soften only the last two beats of hats and throw the last snare into the delay send. Leave the original alone. Ask before replacing automation.”
- “Find three short metallic claps in my library. List them without making sound. Audition only the one I choose.”
- “In a new Set, make a MIDI track named Café Keys. Load Operator if available. Write two bars of syncopated D minor eighth notes at 104 BPM. Lower the track to −16 dB, play it for two bars, then stop.”
- “Read the first clip on Café Keys. Soften the second and fourth notes without moving anything. Read the changes back.”
- “Find Utility in Audio Effects, load it on Café Keys and list its first six controls. Wait before changing them.”
- “Copy that Session clip to beat 0 of an empty Arrangement. Switch back to Arrangement playback and show me the timeline.”

Copying onto occupied timeline space may replace music. Check the destination visually in Live first. Save a copy of valuable projects before giving an assistant editing access.

## Producing a section

Use one MCP connection throughout. Ask for a preview, then approve that exact plan. Stop playback and recording before applying it. The five new editing tools return a single-use `commit` token. Send just that token back to the same tool within ten minutes. Restarting the MCP server, previewing many more plans, or changing the target may require a fresh preview. The older `compose_pattern` and `transform_clip` tools still take the original arguments with their commit key.

1. Use `find_sound` with a short description and optionally a browser folder. Set `refresh=true` after changing the library. Results are ranked by names and cached locally for three minutes. Confirm the instrument and check real pad pitches before composing.
2. `create_instrument_track` sets up a new MIDI track with an available instrument or kit, optional audio effects, controls and levels. `design_sound` changes an existing chain. New devices need to load before the server can check their controls. Keep Hot-Swap off.
3. `write_arrangement_section` creates up to eight parts in empty Session slots on the same row, up to 4,096 notes total. `analyze_performance` reports note lengths, gaps, overlaps and velocity. `humanize_performance` adjusts timing, touch and sustain for guitar, keys, lead, bass or drums. Use a fixed seed for repeatable results.
4. `automate_section` writes up to 16 Session envelopes and checks step midpoints. Only confirm overwrites you intend. If you want timeline copies, finish the music and automation first, check the destination in Live and request the copy once. An accepted copy is still unverified until you check the timeline.
5. Use `verify_production` to check selected tracks, Session counts, envelope samples and optional routing. It never starts playback. Live may automatically record-arm a track after loading an instrument. Check the `armed` list and use `mixer` with `disarm=true` on the intended track while stopped before launching a scene.

Keep the Set still during edits. A sequence of Live actions can finish partway. If it stops, check the reported step and inspect the affected tracks before trying again. The server will never repeat the edit automatically. See the [worked example and safeguards](docs/production-audit.md#production-tools-in-1110).

## What works

### Testing a third-party effect

1. Use `browse` with `path="plugins"` or `find_sound` with the plug-in folder and name. Live must already list the device. Refresh searches after rescanning. Use a fresh, muted test track and keep Hot-Swap off.
2. Use `load_instrument_or_effect` with the exact URI or path. Confirm its device index with `list_devices`. Loading may open the plug-in's window according to Live's own preferences.
3. Use `plugin_presets` for the programs that Live exposes. A single slot has no alternative. Keep the starting index (`selected`) and its name. If the starting program falls outside the first page, look for `selected_name`. To switch, pass the returned `edit_key`, target index and exact name to `select_plugin_preset`. Approve `replace_patch` only if it is safe to discard patch edits. A verified switch returns a fresh key for the same device. Use that key with the starting index and name to return to the original program. Unsaved knob edits may be lost.
4. Inspect `get_device_parameters` again after a change. If only **Device On** appears, only bypass is exposed. Use [Live’s Configure mode](https://help.ableton.com/hc/en-us/articles/209073089-Saving-plug-in-parameter-configurations) to expose controls the plug-in supports, then query again. The plug-in's private preset menu may differ from the programs Live reports.
5. To test a knob on a Session MIDI clip, load an instrument followed by the effect on a fresh MIDI track. Preview `automate_section` using the effect’s path, parameter index and raw range. Confirm overwrites only for disposable curves. Check the resulting values with `get_clip_automation` or `verify_production`.

Example prompt for a Set with the effect already available in Live’s browser

> On a new muted test track with an eight-beat MIDI clip, load Simpler and UAD RealVerb-Pro. Remember the current factory program. Try Acoustic Guitar, check that the controls changed, then return to the starting program. Automate Wet/Dry Mix in four two-beat steps at 0.15, 0.30, 0.55 and 0.21. Read each midpoint back without starting playback.

The [Live 9.7.7 test results](docs/live9-verification.md#uad-factory-programs-and-automation) cover five UAD effects. The fork uses your existing Live browser and does not include third-party plug-ins.

### Tool reference

| Task | Default tools and behavior |
|---|---|
| Inspect a Set | `get_session_info`, `get_tracks_overview`, `get_track_info`, `get_remote_script_info`. Request detail only when needed. A Set name is omitted if unavailable. `saved_arrangement` reads a specified local .als file for timeline clips, locators and tempo points. Unsaved changes are invisible to file inspection. |
| Create tracks and clips | `create_track` appends a named MIDI or audio track. Supplying `clip_length` makes its first MIDI clip in the same edit. `create_clip` targets an empty slot. `rename` works on tracks and Session clips. |
| Write and edit notes | Call `get_notes` first, even on an empty clip. Use `limit=1` for an append. Both `add_notes_to_clip` and `modify_notes` require the exact `edit_key`. Append rows such as `[[60,0,0.5,90],[64,0.5,0.5,78]]` contain pitch, start, duration, velocity and optional mute. Modify with changes such as `[{"note_id":1,"velocity":72}]`. Refresh the key after editing. |
| Write variations | `drum_pads` maps actual kit notes. `compose_pattern` creates accented lanes, chords, strums and arpeggios. `copy_clip` duplicates into an empty Session slot. `transform_clip` can adjust a range by onset and pitch. Both composition tools preview before writing. |
| Find and load sounds | `browse` with an empty path lists roots. `search_browser` matches multiple words and can narrow to a folder or kind. `preview_browser` requests an audible preview or stops it. `load_instrument_or_effect` loads a URI or exact path such as `instruments/Operator`. Disable Hot-Swap and use a fresh track for unfamiliar plug-ins. |
| Design sounds | `list_devices` explores nested racks, `rack_chain` mixes layers and `simpler` reports the sample and supported controls. `set_device_patch` changes up to 32 named controls per request. `plugin_presets` and `select_plugin_preset` use programs exposed by a plug-in. |
| Automate | `get_clip_automation` samples Session envelopes. `write_clip_automation` inserts up to 32 steps and checks their midpoints. Use `device_path=[]` for mixer automation, with parameter 0 for volume, 1 for pan and 2 onward for sends. |
| Organize a Set | `scenes` lists, creates, duplicates, renames and fires Session rows. Disarm tracks before launch. `song_settings` reads or changes meter, metronome and groove where supported. `routing` lists and sets exact track I/O choices while stopped and disarmed. |
| Mix and shape sound | `mixer` reads or changes volume, dB, pan, sends, mute and solo. `get_device_parameters` lists 12 at a time. Use `offset` and `limit=1` to inspect one. `set_device_parameter` checks its range and reads the result back. |
| Play and arrange | `set_tempo`, `playback` and `arrangement`. Fire/stop clips, start/stop playback, seek while stopped, list or add locators, copy Session clips to the timeline, show Arrangement, or use `back_to_arrangement` after triggering Session clips. Starting playback checks whether the beat advances. |

All track, slot, device and parameter indices start at zero. Times are in beats. Four beats make one bar in 4/4. A clip launch is a request subject to Live’s quantization. Check playing status if timing matters. Use the returned `next_offset` to page through results.

### Live 9 limits found in testing

- Live 9.7.7 accepts Session-to-Arrangement copies. It cannot enumerate Arrangement clips through the tested interface. The compact tool requires confirmation of the destination before copying. Check the live timeline visually. A saved copy might be out of date.
- Plug-ins expose only the controls and programs Live makes available. The assistant cannot drive a private plug-in window. A preset change can discard unsaved sound edits. Only authorize it when safe.
- Some parameters expose no usable envelope. Draw the first automation point in Live when necessary. Existing curves can be displaced by step writes. Inspect the result before retrying a partial edit. Full Arrangement automation editing is unavailable.
- Live chooses numeric locator labels. You can rename them in Arrangement. The script reports the actual label and explains any naming limitation.
- Drag raw audio into a clip, Simpler or a Drum Rack pad manually. The newer audio-file clip creation method is missing. For repeatable loading, save the instrument or kit as a preset. Audition requests play through Live's cue output. The server does not listen to or judge the sound.
- Live 9 uses five-field MIDI tuples with integer velocity. Probability, release velocity, velocity deviation and modern permanent note IDs are unavailable. Edits verify track, clip and note revision, replace selected notes, verify the result, and clear the piano-roll selection. Re-read after an edit or Set change. Edits refuse to overwrite notes outside the inspected region.
- The default profile handles Session notes in clips up to 10,000 notes. Large batches and native device loads still take time inside Live. Search yields across display callbacks and reports truncation. For a deep preset, narrow the folder and refresh its URI after restarting Live.
- Advanced upstream tools remain available through `MCP_Server.server` or `ableton-mcp-full` in the local environment. That larger profile includes tools for newer Live versions and optional audio/recording features. Its complete tool set has not been verified in Live 9.

## How it works and what stays local

The client starts [the external server](MCP_Server/live9.py) on standard input/output. It uses the [shared upstream connection](MCP_Server/bridge.py) to send UTF-8 JSON to `127.0.0.1:9877`. The [Remote Script](AbletonMCP_Remote_Script/__init__.py) runs inside Live with the bundled Python 2 interpreter. Socket threads only exchange messages and queue commands. Live’s display callback carries out the music changes and checks delayed results. The default server advertises only music tools, imports no analytics or recording code, and leaves passive listeners off.

The loopback port accepts commands from local programs without authentication. Keep it local. An AI client can share requested Set data with its model provider. The fork itself needs no cloud account. See [the host safety controls](docs/integration-safety.md) for read-only mode and deletion restrictions. The five production commit tools keep a small local progress log in `%LOCALAPPDATA%\AbletonMCP\production.jsonl` with one rotating backup. It records command names, times, counts and numeric indices. It excludes note contents, paths, control values and commit tokens. An unfinished operation requires inspection.

### Maintenance and troubleshooting

- **Play lights up but the song stays still.** Live 9 can report Play with no audio device. If MCP reports `stationary`, stop, check Preferences → Audio and external sync, then try a short section. `verify_production` can check for moving beats and sample the track and master meters. Meter activity confirms internal signal only. The bridge never switches audio devices or changes your system volume.

- **Live cannot find AbletonMCP.** The verified destination is `C:\ProgramData\Ableton\Live 9 Suite\Resources\MIDI Remote Scripts\AbletonMCP\__init__.py`. [Ableton introduced User Library remote scripts in Live 10.1.13](https://help.ableton.com/hc/en-us/articles/209072009-Installing-third-party-remote-scripts). The similarly named Preferences folder is for instant mappings. Live 9 needs the application folder. Restart Live after copying.
- **Custom location or several versions.** After the environment has been created, close Live and run the commands below. Adjust the target to the folder containing `_Framework`. For a permissions error, use a Windows account allowed to write to that application directory.
- **Connection failed.** Check the selected Control Surface, close duplicate Live instances and confirm no other app owns port 9877. Check `%APPDATA%\Ableton\Live 9.7.7\Preferences\Log.txt` for `AbletonMCP`. Windows may briefly keep the previous listener alive when loading a Set. Version 1.10 retries automatically. Wait for loading to finish, then read the Set again. If the old script is loaded, save your work, close Live and run setup.
- **Update.** Close Live and your MCP client, update this branch, and run **Setup-Live9.cmd** again. Reinstall after a Live repair or application update. If you move the checkout, regenerate the environment and update the client paths.
- **Disable or restore.** Set the AbletonMCP Control Surface row to None and close Live. The installer keeps previous files in timestamped `_backup-*` folders inside `AbletonMCP`. To restore a previous script, replace `__init__.py` with its backup and move cached `__init__.pyc` or `__init__.pyo` out of the active folder. Use the matching external checkout.

```powershell
.\.live9\Scripts\python.exe -I -m MCP_Server.remote_script_install --list-targets
.\.live9\Scripts\python.exe -I -m MCP_Server.remote_script_install --target "C:\ProgramData\Ableton\Live 9 Suite\Resources\MIDI Remote Scripts"
.\.live9\Scripts\python.exe -I tools\client_config.py
```

See [verification and measured token use](docs/live9-verification.md) for the actual Live checks, automated tests and measurement commands. Development starts at [upstream commit b13266a](https://github.com/ahujasid/ableton-mcp/commit/b13266a). The fork branch is [codex/live9-compat](https://github.com/ljarvv/ableton-mcp/tree/codex/live9-compat).
