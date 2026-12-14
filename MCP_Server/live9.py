"""Small stdio profile over the upstream TCP commands. No optional services."""
import asyncio
import json
import select
from contextlib import asynccontextmanager
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError

from .bridge import ABLETON_HOST, ABLETON_PORT, AbletonCommandError, AbletonConnection
from .remote_script_install import EXPECTED_REMOTE_SCRIPT_VERSION

connection = AbletonConnection(ABLETON_HOST, ABLETON_PORT)

# Live may reset the old socket between a successful connect and the first
# read during a Set change. Only standalone inspections can safely be replayed.
# Reads used to resolve the target of an edit must fail with the edit.
RECONNECT_READS = frozenset({
    "get_script_info", "get_session_info", "get_tracks_overview", "get_track_info",
    "get_notes", "get_browser_items_at_path", "search_browser", "get_locators",
})


@asynccontextmanager
async def lifespan(server):
    try:
        yield {}
    finally:
        await asyncio.to_thread(connection.disconnect)


mcp = FastMCP("Ableton Live 9", lifespan=lifespan, instructions=(
    "Indices start at zero. Times and lengths are in beats. Inspect the Set before editing. "
    "Never retry a timed-out edit without checking its result."
))


def compact(**fields):
    # Emit one JSON text block. Returning a typed dict would duplicate the
    # payload in structuredContent and a pretty-printed fallback on MCP 1.x.
    return json.dumps({k: v for k, v in fields.items() if v is not None},
                      ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _exchange(command, params):
    # Live replaces the control surface (and closes sockets) on Set changes.
    # Check idle sockets while holding the same lock as a complete exchange.
    with connection._lock:
        if connection.sock and select.select([connection.sock], [], [], 0)[0]:
            connection.disconnect()
            if command not in RECONNECT_READS:
                raise ConnectionError("Live reloaded. Inspect the new Set before editing. No edit sent.")
        if not connection.sock or command == "get_script_info":
            try:
                info = connection.send_command("get_script_info")
                if (not isinstance(info, dict) or info.get("script_version") != EXPECTED_REMOTE_SCRIPT_VERSION
                        or info.get("protocol_version") != 1 or not isinstance(info.get("host_features"), dict)):
                    raise ToolError("Wrong Remote Script. Run this fork's installer and restart Live.")
            except Exception:
                # A command error normally leaves the socket open. A failed
                # handshake must never let the next call skip verification.
                connection.disconnect()
                raise
            if command == "get_script_info":
                return info
        return connection.send_command(command, params)


async def send(command, **params):
    args = {k: v for k, v in params.items() if v is not None}
    try:
        try:
            return await asyncio.to_thread(_exchange, command, args)
        except ConnectionError:
            if command not in RECONNECT_READS:
                raise
            await asyncio.sleep(0.6)
            return await asyncio.to_thread(_exchange, command, args)
    except AbletonCommandError as error:
        raise ToolError(compact(message=str(error), **error.error)) from error
    except (OSError, ValueError) as error:
        raise ToolError(str(error)) from error


@mcp.tool()
async def get_session_info(detail: bool = False):
    """Read the current Set, tempo, meter and playback. Detail adds loop and master levels."""
    r = await send("get_session_info")
    if detail:
        return compact(**r)
    return compact(name=r["name"], tempo=r["tempo"], tracks=r["track_count"],
                   returns=r["return_track_count"], playing=r["is_playing"],
                   beat=r["current_song_time"], meter=[r["signature_numerator"], r["signature_denominator"]])


@mcp.tool()
async def get_remote_script_info():
    """Check the active bridge, embedded Python and host capabilities."""
    r = await send("get_script_info")
    return compact(version=r["script_version"], live=r.get("live"), python=r["python"], **r["host_features"])


@mcp.tool()
async def get_tracks_overview(offset: int = 0, limit: int = 16):
    """List tracks, occupied slots (first 128) and device counts. Limit 1–128."""
    r = await send("get_tracks_overview", offset=offset, limit=limit)
    tracks = [[t["track_index"], t["name"], t["type"], t["clips"], t["devices"]] for t in r["tracks"]]
    return compact(count=r["track_count"], columns="index,name,type,clips,devices", tracks=tracks,
                   partial_clip_counts=any(t["clips_truncated"] for t in r["tracks"]) or None,
                   next_offset=offset + limit if r["truncated"] else None)


@mcp.tool()
async def get_track_info(track_index: int, offset: int = 0, limit: int = 32, detail: bool = False):
    """One track, devices and occupied Session slots in a page of up to 128. Detail adds levels."""
    r = await send("get_track_info", track_index=track_index, offset=offset, limit=limit)
    if detail:
        return compact(**r)
    return compact(index=r["index"], name=r["name"], slots=r["slot_count"],
                   clips=[[s["index"], s["clip"]["name"], s["clip"]["length"], s["clip"]["is_playing"]]
                          for s in r["clip_slots"] if s["has_clip"]],
                   clip_columns="slot,name,beats,playing", devices=[[d["index"], d["name"]] for d in r["devices"]],
                   next_offset=r.get("next_offset"))


@mcp.tool()
async def create_track(name: str, kind: Literal["midi", "audio"] = "midi", clip_length: float | None = None):
    """Append a named track. Optional clip_length creates a MIDI clip in slot 0 in the same edit."""
    r = await send("edit_structure", action="create_track", name=name, kind=kind, clip_length=clip_length)
    return compact(track_index=r["track_index"], name=r["name"], clip_index=0 if clip_length is not None else None)


@mcp.tool()
async def rename(track_index: int, name: str, clip_index: int | None = None):
    """Rename a track, or its Session clip if clip_index is given."""
    action = "set_track_name" if clip_index is None else "set_clip_name"
    r = await send(action, track_index=track_index, clip_index=clip_index, name=name)
    return compact(track_index=track_index, clip_index=clip_index, name=r["name"])


@mcp.tool()
async def create_clip(track_index: int, clip_index: int, length: float = 4):
    """Create a MIDI clip in an empty Session slot."""
    r = await send("create_clip", track_index=track_index, clip_index=clip_index, length=length)
    return compact(track_index=track_index, clip_index=clip_index, length=r["length"])


@mcp.tool()
async def add_notes_to_clip(track_index: int, clip_index: int, notes: list[list[Any]]):
    """Batch append rows [pitch,start,duration,velocity,optional mute]. MIDI pitch and velocity are integers."""
    if not 1 <= len(notes) <= 10000:
        raise ToolError("Supply 1–10000 notes per call")
    fields = ("pitch", "start_time", "duration", "velocity", "mute")
    batch = []
    for i, row in enumerate(notes):
        if len(row) not in (4, 5):
            raise ToolError(f"Note {i} needs pitch, start, duration, velocity and optional mute")
        batch.append(dict(zip(fields, row)))
    r = await send("add_notes_to_clip", track_index=track_index, clip_index=clip_index, notes=batch)
    return compact(track_index=track_index, clip_index=clip_index, added=r["note_count"])


@mcp.tool()
async def get_notes(track_index: int, clip_index: int, offset: int = 0, limit: int = 32):
    """Read Session MIDI notes and the edit key for modify_notes. Limit 1–512."""
    r = await send("get_notes", location="session", track_index=track_index, clip_index=clip_index,
                   offset=offset, limit=limit)
    fields = ("note_id", "pitch", "start_time", "duration", "velocity", "mute")
    return compact(count=r["count"], columns=",".join(fields),
                   notes=[[n[k] for k in fields] for n in r["notes"]],
                   edit_key=[r["track_id"], r["target_id"], r.get("revision")],
                   next_offset=r.get("next_offset"))


@mcp.tool()
async def modify_notes(track_index: int, clip_index: int, edit_key: list[str | None], notes: list[dict[str, Any]]):
    """Use get_notes edit_key. Each edit needs note_id and changed pitch/start_time/duration/velocity/mute."""
    if len(edit_key) != 3:
        raise ToolError("Read get_notes again and pass the complete edit_key")
    r = await send("modify_notes", track_index=track_index, clip_index=clip_index, location="session",
                   target_id=edit_key[0], clip_id=edit_key[1], revision=edit_key[2], notes=notes)
    return compact(track_index=track_index, clip_index=clip_index,
                   modified=r.get("modified_count", len(r.get("modified_ids", []))))


@mcp.tool()
async def browse(path: str = "instruments", offset: int = 0, limit: int = 12):
    """List a folder, e.g. instruments, audio_effects, midi_effects or drums. Limit 1–100."""
    r = await send("get_browser_items_at_path", path=path, offset=offset, limit=limit)
    return compact(path=path, columns="name,loadable,uri",
                   items=[[i["name"], i["is_loadable"], i["uri"]] for i in r["items"]],
                   next_offset=r.get("next_offset"), truncated=r.get("truncated"), reason=r.get("reason"))


@mcp.tool()
async def search_browser(query: str, category: str | None = None, limit: int = 6):
    """Find devices or presets. Narrow by category or browse a folder if truncated."""
    r = await send("search_browser", query=query, category=category, max_results=limit)
    return compact(columns="path,loadable,uri", results=[[i["path"], i["is_loadable"], i["uri"]]
                   for i in r["results"]], truncated=r["truncated"], reason=r.get("reason"),
                   unavailable=r.get("unavailable_categories") or None)


@mcp.tool()
async def load_instrument_or_effect(track_index: int, uri: str):
    """Load a browser URI or exact path such as instruments/Operator. Hot-Swap must be off."""
    r = await send("load_browser_item", track_index=track_index, item_uri=uri)
    return compact(track_index=r["track_index"], loaded=r["item_name"], device_indices=r["device_indices"])


@mcp.tool()
async def get_device_parameters(track_index: int, device_index: int, offset: int = 0, limit: int = 12):
    """Read a parameter page (1–64). Set offset to a parameter index and limit to 1 for just that control."""
    r = await send("get_parameter_page", track_index=track_index, device_index=device_index, offset=offset, limit=limit)
    keys = ("index", "name", "value", "min", "max", "display", "enabled", "quantized")
    return compact(device=r["device"], count=r["count"], columns=",".join(keys),
                   parameters=[[p[k] for k in keys] for p in r["parameters"]], next_offset=r.get("next_offset"))


@mcp.tool()
async def set_device_parameter(track_index: int, device_index: int, parameter_index: int, value: float):
    """Set one enabled control in its reported numeric range and verify readback."""
    page = await send("get_parameter_page", track_index=track_index, device_index=device_index,
                      offset=parameter_index, limit=1)
    if not page["parameters"]:
        raise ToolError("Parameter index out of range")
    p = page["parameters"][0]
    r = await send("set_device_parameter_value", track_index=track_index, target_id=page["track_id"],
                   device_index=device_index, device_id=page["device_id"], parameter_index=parameter_index,
                   parameter_id=p["parameter_id"], value=value)
    return compact(track_index=track_index, device_index=device_index, parameter_index=parameter_index,
                   name=p["name"], value=r["value"], display=r["display"])


@mcp.tool()
async def mixer(track_index: int, volume: float | None = None, volume_db: float | None = None,
                panning: float | None = None, mute: bool | None = None, solo: bool | None = None,
                sends: dict[str, float] | None = None):
    """Read or change track controls. Use volume 0–1 or volume_db, pan -1..1, sends keyed by index."""
    r = await send("get_mixer_state", track_index=track_index)
    if any(v is not None for v in (volume, volume_db, panning, mute, solo, sends)):
        r = await send("set_track_mixer", track_index=track_index, target_id=r["target_id"], volume=volume,
                       volume_db=volume_db, panning=panning, mute=mute, solo=solo, sends=sends)
    return compact(track_index=track_index, volume=r["volume"]["value"], level=r["volume"]["display"],
                   panning=r["panning"]["value"], mute=r["mute"], solo=r["solo"],
                   sends=[s["value"] for s in r["sends"]])


@mcp.tool()
async def set_tempo(tempo: float):
    """Set BPM and verify the result."""
    return compact(**await send("set_tempo", tempo=tempo))


@mcp.tool()
async def playback(action: Literal["start", "stop", "stop_all_clips", "fire_clip", "stop_clip"],
                   track_index: int | None = None, clip_index: int | None = None):
    """Start/stop transport or trigger a Session clip by both indices. Clip launches may be quantized."""
    if action in ("fire_clip", "stop_clip"):
        if track_index is None or clip_index is None:
            raise ToolError("Specify track_index and clip_index")
        await send(action, track_index=track_index, clip_index=clip_index)
        return compact(requested=action, track_index=track_index, clip_index=clip_index)
    return compact(**await send({"start": "start_playback", "stop": "stop_playback"}.get(action, action)))


@mcp.tool()
async def arrangement(action: Literal["show", "back_to_arrangement", "seek", "locators", "add_locator", "copy_clip"],
                      beat: float | None = None, track_index: int | None = None,
                      clip_index: int | None = None, name: str | None = None):
    """Seek while stopped, add/list locators, copy a Session clip (may overwrite), or restore timeline playback after Session."""
    if action == "back_to_arrangement":
        return compact(**await send(action))
    if action == "show":
        return compact(**await send("switch_to_arrangement_view"))
    if action == "locators":
        r = await send("get_locators")
        return compact(locators=[[l["time"], l["name"]] for l in r["locators"]])
    if beat is None or not 0 <= beat <= 1e9:
        raise ToolError("Specify a nonnegative beat")
    if action == "seek":
        return compact(**await send("set_current_song_time", time=beat))
    if action == "add_locator":
        return compact(**await send("create_locator", name=name or "", time=beat))
    if track_index is None or clip_index is None:
        raise ToolError("Supply both Session clip indices")
    await send("duplicate_session_clip_to_arrangement", track_index=track_index,
               clip_index=clip_index, destination_time=beat)
    return compact(track_index=track_index, clip_index=clip_index, copied_to=beat)


def main():
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
