# Ableton MCP for Live 9

Make music in Live from a local MCP client. This fork of [Siddharth Ahuja’s Ableton MCP](https://github.com/ahujasid/ableton-mcp) retains the original [MIT license](LICENSE) and the upstream TCP bridge. The default profile offers 19 music tools. It needs no API key, Supabase account, recorder, audio analysis library or Max for Live.

**Tested on Windows 10 Pro with Ableton Live 9 Suite 9.7.7, 64-bit.** The running Control Surface reported Python 2.7.12. The outside server ran Python 3.12.16. Other Live editions, patch versions and platforms have not been tested.

## Install on Windows

1. Save your work and close Live. Download [the Live 9 branch ZIP](https://github.com/ljarvv/ableton-mcp/archive/refs/heads/codex/live9-compat.zip) and extract it to a permanent, writable folder. If you already have this checkout, use it. The branch is **codex/live9-compat**.
2. Install [uv](https://docs.astral.sh/uv/getting-started/installation/) if needed. In PowerShell, run `winget install --id astral-sh.uv -e`, then reopen PowerShell. Skip this step if the folder already contains `.tools\uv.exe`.
3. Double-click **Setup-Live9.cmd**. It installs a private Python 3.12 environment in `.live9`, installs this checkout using the locked dependencies, copies the Control Surface, and writes client settings. It backs up any replaced script and cached bytecode. It leaves an identical installation alone.
4. Open Live and press **Ctrl+,**. Choose **Link MIDI**. Pick **AbletonMCP** in an empty **Control Surface** row. Leave its **Input** and **Output** at **None**. Keep existing hardware controllers in their own rows.
5. Reopen your MCP client. In Codex, open this folder as a trusted project and start a new chat. For another client, use the settings below. Start with a new Set and ask “What tempo is this Set, and which tracks are empty? Don’t change anything.”

For a quick read-only connection test, open PowerShell in the checkout and run

```powershell
.\.live9\Scripts\python.exe -I tools\check_live9.py
```

Expect 19 tools, Remote Script `1.9.2-live9`, the Live and Python versions, and a short Set summary. This checks the actual stdio client, the installed server and the active Live instance.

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

## Try these prompts

- “In a new Set, make a MIDI track named Café Keys. Load Operator if available. Write two bars of syncopated D minor eighth notes at 104 BPM. Lower the track to −16 dB, play it for two bars, then stop.”
- “Read the first clip on Café Keys. Soften the second and fourth notes without moving anything. Read the changes back.”
- “Find Utility in Audio Effects, load it on Café Keys and list its first six controls. Wait before changing them.”
- “Copy that Session clip to beat 0 of an empty Arrangement. Switch back to Arrangement playback and show me the timeline.”

Copying onto occupied timeline space may replace music. Check the destination visually in Live first. Save a copy of valuable projects before giving an assistant editing access.

## What works

| Task | Default tools and behavior |
|---|---|
| Inspect a Set | `get_session_info`, `get_tracks_overview`, `get_track_info`, `get_remote_script_info`. Request detail only when needed. A Set name is omitted if unavailable. |
| Create tracks and clips | `create_track` appends a named MIDI or audio track. Supplying `clip_length` makes its first MIDI clip in the same edit. `create_clip` targets an empty slot. `rename` works on tracks and Session clips. |
| Write and edit notes | `add_notes_to_clip` accepts a batch of rows such as `[[60,0,0.5,90],[64,0.5,0.5,78]]`. Fields are pitch, start, duration, velocity and optional mute. Use `get_notes` and return its exact `edit_key` to `modify_notes` with changes such as `[{"note_id":1,"velocity":72}]`. |
| Load sounds | `browse`, `search_browser`, `load_instrument_or_effect`. Use exact paths such as `instruments/Operator` or a returned URI. Disable Hot-Swap. Only locally installed and licensed content can load. |
| Mix and shape sound | `mixer` reads or changes volume, dB, pan, sends, mute and solo. `get_device_parameters` lists 12 at a time. Use `offset` and `limit=1` to inspect one. `set_device_parameter` checks its range and reads the result back. |
| Play and arrange | `set_tempo`, `playback` and `arrangement`. Fire/stop clips, start/stop playback, seek while stopped, list or add locators, copy Session clips to the timeline, show Arrangement, or use `back_to_arrangement` after triggering Session clips. |

All track, slot, device and parameter indices start at zero. Times are in beats. Four beats make one bar in 4/4. A clip launch is a request subject to Live’s quantization. Check playing status if timing matters. Use the returned `next_offset` to page through results.

### Live 9 limits found in testing

- Live 9.7.7 accepts Session-to-Arrangement copies. It cannot enumerate Arrangement clips through the tested interface. Check, rename or edit timeline material in Live. You can edit the Session version and copy it again.
- Live chooses numeric locator labels. You can rename them in Arrangement. The script reports the actual label and explains any naming limitation.
- Create audio tracks and load effects normally. Drag audio files into Live manually. The newer audio-file clip creation method is missing.
- Live 9 uses five-field MIDI tuples with integer velocity. Probability, release velocity, velocity deviation and modern permanent note IDs are unavailable. Edits verify track, clip and note revision, replace selected notes, verify the result, and clear the piano-roll selection. Re-read after an edit or Set change. Edits refuse to overwrite notes outside the inspected region.
- The default profile handles Session notes in clips up to 10,000 notes. Large batches and native device loads still take time inside Live. Search yields across display callbacks and reports truncation. For a deep preset, narrow the folder and refresh its URI after restarting Live.
- Advanced upstream tools remain available through `MCP_Server.server` or `ableton-mcp-full` in the local environment. That larger profile includes tools for newer Live versions and optional audio/recording features. Its complete tool set has not been verified in Live 9.

## How it works and what stays local

The client starts [the external server](MCP_Server/live9.py) on standard input/output. It uses the [shared upstream connection](MCP_Server/bridge.py) to send UTF-8 JSON to `127.0.0.1:9877`. The [Remote Script](AbletonMCP_Remote_Script/__init__.py) runs inside Live with the bundled Python 2 interpreter. Socket threads only exchange messages and queue commands. Live’s display callback carries out the music changes and checks delayed results. The default server advertises only music tools, imports no analytics or recording code, and leaves passive listeners off.

The loopback port accepts commands from local programs without authentication. Keep it local. An AI client can share requested Set data with its model provider. The fork itself needs no cloud account. See [the host safety controls](docs/integration-safety.md) for read-only mode and deletion restrictions. If a request times out or reports incomplete rollback, inspect the Set before retrying. The server never automatically repeats a write.

### Maintenance and troubleshooting

- **Live cannot find AbletonMCP.** The verified destination is `C:\ProgramData\Ableton\Live 9 Suite\Resources\MIDI Remote Scripts\AbletonMCP\__init__.py`. [Ableton introduced User Library remote scripts in Live 10.1.13](https://help.ableton.com/hc/en-us/articles/209072009-Installing-third-party-remote-scripts). The similarly named Preferences folder is for instant mappings. Live 9 needs the application folder. Restart Live after copying.
- **Custom location or several versions.** After the environment has been created, close Live and run the commands below. Adjust the target to the folder containing `_Framework`. For a permissions error, use a Windows account allowed to write to that application directory.
- **Connection failed.** Check the selected Control Surface, close duplicate Live instances and confirm no other app owns port 9877. Check `%APPDATA%\Ableton\Live 9.7.7\Preferences\Log.txt` for `AbletonMCP`. Reopen the client. During a Set change, wait for Live to finish, then read the Set again.
- **Update.** Close Live and your MCP client, update this branch, and run **Setup-Live9.cmd** again. Reinstall after a Live repair or application update. If you move the checkout, regenerate the environment and update the client paths.
- **Disable or restore.** Set the AbletonMCP Control Surface row to None and close Live. The installer keeps previous files in timestamped `_backup-*` folders inside `AbletonMCP`. To restore a previous script, replace `__init__.py` with its backup and move cached `__init__.pyc` or `__init__.pyo` out of the active folder. Use the matching external checkout.

```powershell
.\.live9\Scripts\python.exe -I -m MCP_Server.remote_script_install --list-targets
.\.live9\Scripts\python.exe -I -m MCP_Server.remote_script_install --target "C:\ProgramData\Ableton\Live 9 Suite\Resources\MIDI Remote Scripts"
.\.live9\Scripts\python.exe -I tools\client_config.py
```

See [verification and measured token use](docs/live9-verification.md) for the actual Live checks, automated tests and measurement commands. Development starts at [upstream commit b13266a](https://github.com/ahujasid/ableton-mcp/commit/b13266a). The fork branch is [codex/live9-compat](https://github.com/ljarvv/ableton-mcp/tree/codex/live9-compat).
