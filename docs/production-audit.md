# Live 9 production audit

This review covers the local MCP server, the Remote Script and the Live 9 interfaces they call. The aim is to turn a musical brief into inspectable, reversible steps. Protect the existing performance, work on a variation where practical and check the result in Live.

## What the teams found

| Area | Finding | Changes and boundaries |
|---|---|---|
| Connecting | On Windows a Set change can leave the previous exclusive listener on 127.0.0.1 port 9877. The previous script gave up after the first bind failed with error 10048. | Retry on display callbacks after 0.25 seconds, doubling up to five seconds. Disconnect cancels the retry. Keep the exclusive bind. Only standalone reads can reconnect automatically. Never replay an edit. |
| Kits and libraries | MIDI note numbers differ between kits. The older tool list hid user folders, nested instruments and previews. | Discover available roots, search by folder, words and kind, audition through the cue bus and inspect populated pads, layers and choke groups. Read Simpler sample markers, modes and voices when available. |
| Instruments and effects | Rack chains, VST programs and most parameter pages were hard to reach. | Follow device and chain indices, find parameters by name, inspect quantized choices, set named patches in batches, mix chains, and change exposed programs with explicit replacement consent. Private plug-in windows remain outside the API. |
| Phrasing | Individual note entry costs context and can flatten dynamics. | Generate repeated lanes, chord voicings, strums, arpeggios, accents, ghost hits and seeded variations. Preview and commit on the same revision. Adapt only selected pitches and beat ranges. |
| Envelopes and mixer | Plain parameter writes can override automation. Step insertion can displace an existing curve. | Protect automated or disabled knobs. Sample Session device or mixer envelopes. Require explicit overwrite consent when automation may exist. Validate all steps first, check the midpoint of each, and report partial failures. Original curves cannot be reconstructed reliably. |
| Performance and arranging | Live 9 exposes scenes and track routing, but the running API tested here cannot enumerate Arrangement clips. | Scene variations, exact I/O names, return/master mixing, playback and confirmed timeline copies. Read a separate saved-file snapshot when needed. Changes made after saving are invisible there. |
| Audio and sampling | Live 9 lacks the newer audio import call. Browser loading depends on selection and Hot-Swap. | Prevent raw media, clips and Sets from going through the device loader. Drag a raw sample onto the intended pad or Simpler by hand. Store a preset to load the sound again. No audio recording, transcription, plug-in GUI control, rendering or automatic mastering in this profile. |

## How to use a musical brief

For “make a lopsided industrial groove that blooms into a glassy ending,” an assistant should first ask Live for the meter, populated kit notes and available instruments. Decide which part to keep stable, where to add contrast, and how long the phrase should last. Use an empty slot or a copy for variations. Avoid firing scenes, loading sounds or starting previews during read-only inspection.

1. Inspect `get_session_info`, `get_tracks_overview`, then `list_devices` and `drum_pads` on the chosen track. A top-level rack at index 0 has path `[0]`. Its second chain is `[0,1]`, and the first device in that chain is `[0,1,0]`.
2. Search the relevant branch of the library. Try `browse(path="")` for roots and `search_browser(query="metal clap",kind="sample",category="user_folders")`. Narrow a truncated search. Audition only when requested. Check the instrument and effect names after a load.
3. For 7/8 use 3.5 quarter-note beats per bar. One example with a kick on 52 and hats on 83 is `{"beats":3.5,"step":0.25,"swing":56,"lanes":{"52":"X...x..","83":"xg"}}`. Use pitches discovered on the current kit. Each lane repeats. A dot rests, x hits, X accents and g plays a ghost hit. For harmony try `{"beats":8,"chords":[[50,57,60,65],[55,62,65,69]],"arp":"updown"}`. Use `arp="block"` and `strum=0.018` for a rolled chord, or a negative strum to play high voices first.
4. Supply the track and slot to `compose_pattern`. Inspect the count and first eight events. Repeat the exact arguments with the returned `commit` to write. A changed target or plan invalidates that key. After writing, check the result. A creation failure can leave an empty clip. Inspect the slot before trying again.
5. Use `copy_clip` and preview `transform_clip` with `{"pitches":[83],"start":2,"ops":{"velocity":{"multiply":0.5}}}` to soften just the final hats. Start is inclusive, end exclusive. Muted notes stay unchanged. Composition and timing edits need zero-start loops. These tools handle up to 4,096 notes. Deliberately transformed times use the upstream four-decimal beat rounding. Direct note batches retain explicit timing.
6. Explore effects using `get_device_parameters` with a name query. Use the returned IDs and exact control names in `set_device_patch`. Follow `next_offset` even after an empty filtered page. Use `plugin_presets` only where the instrument exposes programs. Replacing a preset may discard the current patch.
7. For a delay throw, inspect the clip envelope for the send that feeds the delay. With `device_path=[]`, parameter 2 is send A and 3 is send B. Insert steps within the returned beat range using the parameter's raw value range. Ask before overwriting existing data. A midpoint check does not verify the whole curve or guarantee audible output.

## Review and verification

- **First pass** — Three independent reviews checked the fork against Live 9 capabilities for sound design, sampling and production workflow. Separate implementers added the tools. The external process handles music generation, previews and saved-file parsing. Live calls stay on the Control Surface callback.
- **Second pass** — Reviewers found that automated knob movement could masquerade as a preset load, a same-length clip replacement could receive notes, and a stale I/O channel could refer to a different source. The revised code checks new device identities, exact clip identities, note revisions, loop markers and the current routing type. Recording and frozen-track guards were added to sound edits. Mixer envelope writes honor mixer policy.
- **Final checks** — Windows CPython 2.7.18 recovered after eight simulated exclusive-port conflicts. An isolated Codex client called this MCP server and the Remote Script on a temporary port against a simulated Set. A separate real Codex read of a saved Live 9.7.7 file returned timeline clips, tempo events and locators without changing its checksum. The file reader accepts an explicit local path up to 16 MiB compressed and 64 MiB expanded. It never opens audio references or writes projects.
- **Automated music test** — [The production test](../tests/test_live9_production.py) uses real MCP dispatch and simulated Live objects. It maps pads at 52 and 83, writes an 18-note swung 7/8 part, copies it, softens six hats, automates an effect, changes a mixer level and checks the source clip. [The verification record](live9-verification.md) distinguishes the previous real application checks from these simulations.
- **Live session follow-up** — The full-band test found browser roots that expose children despite a false folder flag and VST identifiers under `query:Plugins#VST:`. The updated script handles both and skips unavailable Arrangement collections during snapshots. The server can save a separate JSON checkpoint of Session data while stopped. Neither the upstream MCP project nor the documented [Live 9 Song interface](https://midiremotescripts.structure-void.com/reference/live9/Live.Song.runtime/) offers a native Set save. Always use Live to save the editable project.

## Production tools in 1.11.0

Use the configured `ableton9` MCP connection. No desktop control, arbitrary Python tool or second copy of Live is needed. Keep one server process alive for the entire preview and commit. Run the [connection check](../README.md#install-on-windows) first.

### Two-track example

Pick a new, disposable Set with playback stopped. Search with `find_sound` for an instrument and kit you have installed. For example, if Analog and Chorus are available, preview `create_instrument_track` with these arguments.

```json
{"name":"Haze","instrument":"instruments/Analog","effects":["audio_effects/Chorus"],"mix":{"volume":0.38}}
```

Check the proposed track index and paths. To apply a preview, call the **same tool** again with just the returned token, for example `{"commit":"<token from this preview>"}`. Preview the kit in another call and commit it separately. Inspect its actual pitches with `drum_pads`. For existing devices use `get_device_parameters` with `query` and `brief=true` to identify controls. Check their ranges in the full result before applying a patch such as `{"track_index":4,"patches":[[1,[["Dry/Wet",0.22]]]]}` with `design_sound`. Use the raw value in the device's range. Include the parameter index before the exact name to distinguish duplicate labels.

Suppose the new tracks are 4 and 5, kick and snare are 36 and 38, and slot 0 is empty on both. Preview `write_arrangement_section` with the following arguments. Substitute actual indices and pitches.

```json
{
  "beats": 8,
  "clip_index": 0,
  "parts": [
    {"track_index":4,"name":"Haze A","chords":[[50,57,60,65],[48,55,59,64]],"strum":0.026,"gate":0.94},
    {"track_index":5,"name":"Pocket A","lanes":{"36":"X...x..g","38":"....X..."},"swing":56}
  ]
}
```

Commit the section once. Inspect both clips with `analyze_performance` and `{"track_index":[4,5],"clip_index":0}`. Preview `humanize_performance` with `{"track_index":4,"clip_index":0,"style":"keys","amount":0.45,"seed":9}`. Compare before and after summaries before applying. This tool edits the chosen Session clip in place. Use `copy_clip` first to preserve an earlier performance.

For a subtle mixer pan change, preview `automate_section` on the new keyboard clip with the following arguments.

```json
{"envelopes":[{"track_index":4,"clip_index":0,"device_path":[],"parameter_index":1,"steps":[[0,4,-0.1],[4,4,0.1]]}]}
```

Live's automation flag may refer to the entire clip. If you need multiple envelopes on one clip, review existing curves and approve `overwrite=true` only when safe. To copy a finished clip to the timeline as part of this call, supply `arrangement_beat` and `destination_confirmed=true` **only after checking the destination in Live**. Copying can replace existing music.

Check `verify_production` with `{"track_indices":[4,5],"clip_index":0,"expected_notes":{"4":8},"envelopes":[[4,[],1,[[2,-0.1],[6,0.1]]]],"routing":true}`. These checks cover selected Session data and sampled values. Meter readings are instantaneous. Inspect the timeline separately, save in Live, then use `saved_arrangement` with the full path and `compare` rows as described in [Saving your work](../README.md#saving-your-work).

### Review findings and safeguards

- Identity checks cover the current Set, track, slot, clip, device, parameter and MIDI revision as applicable. Guarded writes compare actual content after the edit. Raw appends require a fresh `get_notes` edit key. An accepted timeline copy is reported separately.
- Previews keep up to eight plans per group (section tools and sound tools), each limited to 512 KiB and ten minutes. Once application starts, the token is consumed even on failure. A blocked playback check before application leaves it available for revalidation.
- Each commit rechecks its plan. One process rejects concurrent edits. The production tools check playback, recording, targeted control values, mixer settings and send destinations where applicable in the Live callback that applies the edit. Avoid changing the Set or using another controller during a commit. Live lacks atomic multi-track transactions. Changes to an earlier track may already be complete when a later track fails.
- If a plan fails partway, keep the reported completed tracks or envelope indices. Read affected slots and devices before deciding what remains. `production.jsonl` records the accepted commands for local troubleshooting. An interrupted command can have an unknown outcome. Never replay a whole section on a timeout.
- `save_checkpoint` reads across multiple callbacks and stops on incomplete note reads or detected structural changes. The response and filename flag omitted data or old-host captures. See [the verification record](live9-verification.md) for the measured costs and current scope of real-host testing.

## Repeatable checks in Live 9.7.7

1. Save existing work, close Live and run the updated setup. Reopen Live with a new disposable Set. Run the [read-only connection check](../README.md#install-on-windows). Verify the active version is `1.11.0-live9`.
2. Open another disposable Set, wait for loading and read its tracks. Repeat to check automatic reconnection. Never run write tests on a valuable Set.
3. Look up a stock kit under Drums and a preset in a nested folder. Check that both searches reach children. Load the kit on a fresh MIDI track, map its pads, preview and write one bar. Read the notes, copy the clip, soften the hats on the copy and compare both clips in Live. Lower the level before auditioning.
4. Try a stock effect and a locally installed plug-in. Check that the reported controls match Live. Test a short Session envelope on the copy and inspect the curve. Try a sample preview at low cue level and stop it. Leave unavailable controls alone.
5. Disarm all tracks. Launch the variation, confirm playback and mixer levels, then stop. Confirm the first clip is intact. Copy the variation to an empty timeline region. Save the disposable Set in Live. Check the saved timeline with `saved_arrangement` and inspect the copied automation in Live.

## API references

The [Live 9 runtime reference](https://midiremotescripts.structure-void.com/reference/live9/Live.Track.runtime/) describes the classic routing strings. See [Scene](https://midiremotescripts.structure-void.com/reference/live9/Live.Scene.runtime/), [Browser](https://midiremotescripts.structure-void.com/reference/live9/Live.Browser.runtime/), [Sample](https://midiremotescripts.structure-void.com/reference/live9/Live.Sample.runtime/), [Simpler](https://midiremotescripts.structure-void.com/reference/live9/Live.SimplerDevice.runtime/) and [Clip](https://midiremotescripts.structure-void.com/reference/live9/Live.Clip.runtime/) for the corresponding Live objects. The [Push automation component](https://github.com/gluon/AbletonLive9_RemoteScripts/blob/master/pushbase/automation_component.py#L74-L125) illustrates envelope access. These are community references. The installed host and each plug-in determine actual capabilities.
