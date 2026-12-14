"""Small stdio profile over the upstream TCP commands. No optional services."""
import asyncio
import json
import logging
import os
import select
import threading
import time
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import StrictBool

from . import composer, palette, production, saved_set, sound_tools, studio, verification, workflow
from .bridge import ABLETON_HOST, ABLETON_PORT, AbletonCommandError, AbletonConnection
from .remote_script_install import EXPECTED_REMOTE_SCRIPT_VERSION

connection = AbletonConnection(ABLETON_HOST, ABLETON_PORT)


@dataclass
class _Call:
    """Shared by the worker threads of one tool call, never by other calls."""
    tool: str
    set_id: str | None = None
    exchanges: int = 0
    committing: bool = False
    started: float = 0


_call = ContextVar("_call", default=None)
_log = logging.getLogger(__name__)
_progress = logging.getLogger("ableton9.progress")
_progress.propagate = False
_production = frozenset({"write_arrangement_section", "automate_section", "humanize_performance",
                         "create_instrument_track", "design_sound"})
_inspections = frozenset({
    "get_session_info", "get_remote_script_info", "get_tracks_overview", "get_track_info",
    "get_notes", "browse", "search_browser", "find_sound", "drum_pads", "list_devices",
    "plugin_presets", "get_clip_automation", "verify_production", "analyze_performance",
    "get_device_parameters", "saved_arrangement",
})
_edit_lock = threading.Lock()


def _enable_progress():
    """Only in the stdio server. A full or read-only disk must never interrupt Live."""
    try:
        folder = Path(os.getenv("LOCALAPPDATA") or Path.home() / ".local" / "state") / "AbletonMCP"
        folder.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(folder / "production.jsonl", maxBytes=262144,
                                      backupCount=1, encoding="utf8", delay=True)
        _progress.addHandler(handler)
        _progress.setLevel(logging.INFO)
    except OSError:
        _log.warning("Local progress log unavailable")


def _record(scope, event, params=None):
    if not scope or not scope.committing or not _progress.isEnabledFor(logging.INFO):
        return
    # Never log tool arguments, error strings, note data, paths or preview tokens.
    indices = {k: v for k, v in (params or {}).items()
               if k in ("track_index", "clip_index", "parameter_index") and type(v) is int}
    _progress.info(compact(time=round(time.time(), 3), tool=scope.tool, event=event,
                           elapsed_ms=round(1000 * (time.monotonic() - scope.started)),
                           completed_commands=scope.exchanges, **indices))


class LiveServer(FastMCP):
    async def list_tools(self):
        # Generated argument titles repeat the field names. Preserve every type,
        # constraint and non-null default, including zero and false.
        tools = await super().list_tools()
        for tool in tools:
            schema = dict(tool.inputSchema)
            schema.pop("title", None)
            schema["properties"] = {
                key: {k: v for k, v in field.items()
                      if k != "title" and not (k == "default" and v is None)}
                for key, field in schema["properties"].items()
            }
            tool.inputSchema = schema
        return tools

    async def call_tool(self, name, arguments):
        start = time.monotonic()
        scope = _Call(name, committing=name in _production and (arguments or {}).get("commit") is not None,
                      started=start)
        # A single tool can span several TCP exchanges. Never queue a second edit
        # behind a running one, where it might see a different slot or track.
        exclusive = name not in _inspections and (name not in _production or scope.committing)
        if exclusive and not _edit_lock.acquire(blocking=False):
            raise ToolError("Another Live operation is in progress. No edit sent. Inspect before continuing.")
        token = _call.set(scope)
        ok = False
        try:
            _record(scope, "attempt")
            result = await super().call_tool(name, arguments)
            ok = True
            return result
        finally:
            _call.reset(token)
            if exclusive:
                _edit_lock.release()
            _record(scope, "complete" if ok else "inspect")
            # Log measurements only. Names, notes, paths and parameter values stay private.
            _log.debug("tool=%s exchanges=%d elapsed_ms=%d success=%s", name, scope.exchanges,
                       round(1000 * (time.monotonic() - start)), ok)

# Live may reset the old socket between a successful connect and the first
# read during a Set change. Only standalone inspections can safely be replayed.
# Reads used to resolve the target of an edit must fail with the edit.
RECONNECT_READS = frozenset({
    "get_script_info", "get_session_info", "get_tracks_overview", "get_track_info",
    "get_notes", "get_browser_items_at_path", "search_browser", "get_locators",
    "get_browser_roots", "get_drum_pads", "get_device_page", "get_plugin_presets",
    "get_clip_automation", "get_parameter_page", "get_target_identity",
})


def _can_reconnect(command, scope):
    if command not in RECONNECT_READS:
        return False
    return not scope or (not scope.exchanges and scope.tool in _inspections)


@asynccontextmanager
async def lifespan(server):
    try:
        yield {}
    finally:
        await asyncio.to_thread(connection.disconnect)


mcp = LiveServer("Ableton Live 9", lifespan=lifespan, instructions=(
    "Indices start at zero. Times and lengths are in beats. Inspect the Set before editing. "
    "Never retry a timed-out edit without checking its result. For creative briefs, "
    "check available sounds and actual drum pad notes, preview musical patterns, then verify edits. "
    "Track types include track, return and master (index 0). Device paths alternate device and chain indices. "
    "Prefer find_sound, write_arrangement_section and targeted queries. Keep preview tokens in this connection."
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
        scope = _call.get()
        if connection.sock and select.select([connection.sock], [], [], 0)[0]:
            connection.disconnect()
            if not _can_reconnect(command, scope):
                raise ConnectionError("Live reloaded. Inspect the new Set before editing. No edit sent.")
        if not connection.sock or command == "get_script_info":
            try:
                info = connection.send_command("get_script_info")
                if (not isinstance(info, dict) or info.get("script_version") not in (
                        EXPECTED_REMOTE_SCRIPT_VERSION, "1.10.1-live9", "1.10.0-live9", "1.9.2-live9")
                        or info.get("protocol_version") != 1 or not isinstance(info.get("host_features"), dict)):
                    raise ToolError("Wrong Remote Script. Run this fork's installer and restart Live.")
                connection.script_version = info["script_version"]
                connection.capabilities = frozenset(info.get("capabilities", ()))
                current_host = connection.script_version == EXPECTED_REMOTE_SCRIPT_VERSION
                connection.set_id = info.get("set_id") if current_host else None
                if current_host and not (isinstance(connection.set_id, str) and connection.set_id
                                         and info.get("guarded_controls") is True):
                    raise ToolError("Missing Live edit guards. Run Setup-Live9.cmd and restart Live.")
            except Exception:
                # A command error normally leaves the socket open. A failed
                # handshake must never let the next call skip verification.
                connection.disconnect()
                raise
        current = getattr(connection, "set_id", None)
        if scope:
            if scope.exchanges and scope.set_id != current:
                raise ToolError("Live Set changed during this operation. Inspect the Set for partial results.")
            scope.set_id = current
        if command == "get_script_info":
            if scope:
                scope.exchanges += 1
            return info
        # A running Live instance may still have the previous script cached.
        # Its write handlers lack the new guards. Retain inspection only.
        if ((connection.capabilities and command not in connection.capabilities) or
                (not current and not command.startswith("get_") and command != "search_browser") or
                (connection.script_version == "1.9.2-live9" and (
                    command == "search_browser" and "kind" in params or
                    command == "get_parameter_page" and "query" in params or
                    command == "get_simpler"))):
            raise ToolError("This feature needs the updated Remote Script. Save your work, close Live, "
                            "run Setup-Live9.cmd and reopen Live.")
        if current:
            if params.get("set_id", current) != current:
                raise ToolError("The target Live Set has changed. Inspect it again.")
            params = dict(params, set_id=current)
        result = connection.send_command(command, params)
        if scope:
            scope.exchanges += 1
            if not command.startswith("get_") and command != "search_browser":
                _record(scope, command, result if command == "edit_structure" else params)
        return result


async def send(command, **params):
    args = {k: v for k, v in params.items() if v is not None}
    try:
        try:
            return await asyncio.to_thread(_exchange, command, args)
        except ConnectionError:
            scope = _call.get()
            if not _can_reconnect(command, scope):
                raise
            await asyncio.sleep(0.6)
            return await asyncio.to_thread(_exchange, command, args)
    except AbletonCommandError as error:
        if command == "set_current_song_time" and "Readback mismatch" in str(error):
            message = (f"{error}. Check the stopped playhead with get_session_info. "
                       "If it did not move, check Audio Preferences and external sync.")
            if error.error.get("details", {}).get("rollback_complete") and args.get("time", 1e9) <= 1e9 - 0.001:
                message += f" Only for a tiny rounding error, consider beat {args['time'] + 0.001:.6f}."
            raise ToolError(compact(message=message, **error.error)) from error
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
    return compact(version=r["script_version"], live=r.get("live"), python=r["python"],
                   update_available=EXPECTED_REMOTE_SCRIPT_VERSION if r["script_version"] != EXPECTED_REMOTE_SCRIPT_VERSION else None,
                   **r["host_features"])


@mcp.tool()
async def get_tracks_overview(offset: int = 0, limit: int = 16):
    """Track page with Session clip counts (first 128 slots), devices and active mute, solo, arm indices."""
    r = await send("get_tracks_overview", offset=offset, limit=limit)
    tracks = [[t["track_index"], t["name"], t["type"], t["clips"], t["devices"]] for t in r["tracks"]]
    flags = {key: [t["track_index"] for t in r["tracks"] if t.get(field)]
             for key, field in (("muted", "mute"), ("solo", "solo"), ("armed", "arm"))}
    return compact(count=r["track_count"], columns="index,name,type,session_clips,devices", tracks=tracks,
                   **{key: value for key, value in flags.items() if value},
                   partial_clip_counts=any(t["clips_truncated"] for t in r["tracks"]) or None,
                   next_offset=offset + limit if r["truncated"] else None)


@mcp.tool()
async def get_track_info(track_index: int, offset: int = 0, limit: int = 32, detail: bool = False):
    """One track, devices and occupied Session slots in a page of up to 128. Detail adds levels."""
    r = await send("get_track_info", track_index=track_index, offset=offset, limit=limit)
    if detail:
        return compact(**r)
    return compact(index=r["index"], name=r["name"], slots=r["slot_count"], track_id=r["target_id"],
                   mute=r.get("mute") or None, solo=r.get("solo") or None, arm=r.get("arm") or None,
                   clips=[[s["index"], s["clip"]["name"], s["clip"]["length"], s["clip"]["is_playing"]]
                          for s in r["clip_slots"] if s["has_clip"]],
                   clip_columns="slot,name,beats,playing", devices=[[d["index"], d["name"]] for d in r["devices"]],
                   next_offset=r.get("next_offset"))


@mcp.tool()
async def create_track(name: str, kind: Literal["midi", "audio"] = "midi", clip_length: float | None = None):
    """Append a named track. Optional clip_length creates a MIDI clip in slot 0 in the same edit."""
    r = await send("edit_structure", action="create_track", name=name, kind=kind, clip_length=clip_length)
    return compact(track_index=r["track_index"], track_id=r.get("target_id"), name=r["name"],
                   clip_index=0 if clip_length is not None else None)


async def _target(track_index, clip_index=None, track_id=None, occupied=True):
    identity = await send("get_target_identity", track_index=track_index, clip_index=clip_index)
    if track_id is not None and identity["target_id"] != track_id:
        raise ToolError("Track changed. Read get_track_info again.")
    args = {"target_id": identity["target_id"]}
    if clip_index is not None:
        args["slot_id"] = identity["slot_id"]
        if occupied != bool(identity["clip"]):
            raise ToolError("Slot empty" if occupied else "Slot already occupied")
        if occupied:
            args["clip_id"] = identity["clip"]["target_id"]
    return args


@mcp.tool()
async def rename(track_index: int, name: str, clip_index: int | None = None, track_id: str | None = None):
    """Rename a track, or its Session clip if clip_index is given."""
    action = "set_track_name" if clip_index is None else "set_clip_name"
    guard = await _target(track_index, clip_index, track_id)
    r = await send(action, track_index=track_index, clip_index=clip_index, name=name, **guard)
    return compact(track_index=track_index, clip_index=clip_index, name=r["name"])


@mcp.tool()
async def create_clip(track_index: int, clip_index: int, length: float = 4, track_id: str | None = None):
    """Create a MIDI clip in an empty Session slot."""
    guard = await _target(track_index, clip_index, track_id, occupied=False)
    r = await send("create_clip", track_index=track_index, clip_index=clip_index, length=length, **guard)
    return compact(track_index=track_index, clip_index=clip_index, length=r["length"])


@mcp.tool()
async def add_notes_to_clip(track_index: int, clip_index: int, notes: list[list[Any]], edit_key: list[str]):
    """Append [pitch,start,duration,velocity,optional mute] rows with get_notes edit_key. Verify readback."""
    if len(edit_key) != 3 or not all(edit_key):
        raise ToolError("Read get_notes with limit=1 and pass its full edit_key")
    if not 1 <= len(notes) <= 10000:
        raise ToolError("Supply 1–10000 notes per call")
    fields = ("pitch", "start_time", "duration", "velocity", "mute")
    batch = []
    for i, row in enumerate(notes):
        if len(row) not in (4, 5):
            raise ToolError(f"Note {i} needs pitch, start, duration, velocity and optional mute")
        batch.append(dict(zip(fields, row)))
    r = await send("add_notes_to_clip", track_index=track_index, clip_index=clip_index, notes=batch,
                   target_id=edit_key[0], clip_id=edit_key[1], revision=edit_key[2])
    if r.get("verified") is not True or r.get("note_count") != len(batch):
        raise ToolError("Append outcome unverified. Inspect get_notes before retrying.")
    return compact(track_index=track_index, clip_index=clip_index, added=r["note_count"], verified=True)


@mcp.tool()
async def get_notes(track_index: int, clip_index: int, offset: int = 0, limit: int = 32):
    """Read Session MIDI notes and edit_key for append or modify. Limit 1–512."""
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
    if len(edit_key) != 3 or not all(edit_key):
        raise ToolError("Read get_notes again and pass the complete edit_key")
    r = await send("modify_notes", track_index=track_index, clip_index=clip_index, location="session",
                   target_id=edit_key[0], clip_id=edit_key[1], revision=edit_key[2], notes=notes)
    if r.get("verified") is not True or r.get("modified_count") != len(notes) or r.get("clip_id") != edit_key[1]:
        raise ToolError("Edit outcome unverified. Inspect get_notes before retrying.")
    return compact(track_index=track_index, clip_index=clip_index, modified=r["modified_count"], verified=True)


@mcp.tool()
async def browse(path: str = "instruments", offset: int = 0, limit: int = 12, kinds: bool = False):
    """List a folder (1–100 items). Use an empty path for library roots. kinds adds file types."""
    if not path:
        return compact(roots=(await send("get_browser_roots"))["roots"])
    r = await send("get_browser_items_at_path", path=path, offset=offset, limit=limit)
    return compact(path=path, columns="name,loadable,uri" + (",kind" if kinds else ""),
                   items=[[i["name"], i["is_loadable"], i["uri"]] + ([i.get("kind")] if kinds else []) for i in r["items"]],
                   next_offset=r.get("next_offset"), truncated=r.get("truncated"), reason=r.get("reason"))


@mcp.tool()
async def search_browser(query: str, category: str | None = None, limit: int = 6, kind: str | None = None):
    """Search words under a category or folder. Filter kind e.g. sample, device or preset. Narrow if truncated."""
    r = await send("search_browser", query=query, category=category, max_results=limit, kind=kind)
    # A running 1.10.0 surface can mark a query root as a non-folder.
    # Page its children directly until Live reloads the fixed script.
    if (category and "/" not in category and r.get("visited") == 1 and not r["truncated"]
            and not r["results"] and not r.get("unavailable_categories")):
        terms = query.lower().split()
        for offset in range(0, 500, 100):
            page = await send("get_browser_items_at_path", path=category, offset=offset, limit=100)
            for item in page["items"]:
                label = item["name"].lower()
                if kind and item.get("kind") != kind:
                    continue
                if any(t in label for t in terms) and all(t in label or t in category.lower() for t in terms):
                    r["results"].append(dict(item, path=category + "/" + item["name"]))
                if len(r["results"]) == limit:
                    break
            if len(r["results"]) == limit or page.get("next_offset") is None:
                break
        if page["items"] or r["results"]:
            r.update(truncated=True, reason="Top level only. Search a subfolder or reload the updated surface.")
    return compact(columns="path,loadable,uri,kind", results=[[i["path"], i["is_loadable"], i["uri"], i.get("kind")]
                   for i in r["results"]], truncated=r["truncated"], reason=r.get("reason"),
                   unavailable=r.get("unavailable_categories") or None)


@mcp.tool()
async def load_instrument_or_effect(track_index: int, uri: str, track_id: str | None = None):
    """Load a browser URI or exact path such as instruments/Operator. Hot-Swap must be off."""
    guard = await _target(track_index, track_id=track_id)
    r = await send("load_browser_item", track_index=track_index, item_uri=uri, **guard)
    return compact(track_index=r["track_index"], loaded=r["item_name"], device_indices=r["device_indices"])


@mcp.tool()
async def get_device_parameters(track_index: int, device_index: int = 0, offset: int = 0, limit: int = 12,
                                query: str | None = None, track_type: str | None = None,
                                device_path: list[int] | None = None, brief: bool = False):
    """Find controls by name or offset. Limit 1–64. brief returns displays. Automation 1 playing, 2 overridden."""
    r = await send("get_parameter_page", track_index=track_index, device_index=device_index, offset=offset,
                   limit=limit, query=query, track_type=track_type, device_path=device_path)
    studio.observe_parameters(r, offset=offset, query=query)
    # An empty filtered page alone cannot establish which controls are exposed.
    hint = None
    if r["count"] == 1 and r["parameters"] and r["parameters"][0]["name"] == "Device On":
        hint = "Only Live's on/off switch is exposed. For a plug-in, check Configure in Live."
    if brief:
        return compact(device=r["device"], count=r["count"], columns="index,name,display",
                       parameters=[[p["index"], p["name"], p["display"]] for p in r["parameters"]],
                       next_offset=r.get("next_offset"), hint=hint)
    keys = ("index", "name", "value", "min", "max", "display", "enabled", "quantized")
    return compact(device=r["device"], count=r["count"], columns=",".join(keys) + ",automation",
                   edit_key=[r["track_id"], r["device_id"]], choices=r.get("choices"),
                   choices_truncated=r.get("choices_truncated"),
                   parameters=[[p[k] for k in keys] + [p.get("automation")] for p in r["parameters"]],
                   next_offset=r.get("next_offset"), hint=hint)


@mcp.tool()
async def set_device_parameter(track_index: int, device_index: int, parameter_index: int, value: float,
                               track_type: str | None = None, device_path: list[int] | None = None):
    """Set one enabled control in its reported numeric range and verify readback."""
    page = await send("get_parameter_page", track_index=track_index, device_index=device_index,
                      offset=parameter_index, limit=1, track_type=track_type, device_path=device_path)
    if not page["parameters"]:
        raise ToolError("Parameter index out of range")
    p = page["parameters"][0]
    r = await send("set_device_parameter_value", track_index=track_index, target_id=page["track_id"],
                   device_index=device_index, device_id=page["device_id"], parameter_index=parameter_index,
                   parameter_id=p["parameter_id"], value=value, expected_value=p["value"],
                   track_type=track_type, device_path=device_path)
    return compact(track_index=track_index, device_index=device_index if not device_path else None,
                   device_path=device_path, track_type=track_type, parameter_index=parameter_index,
                   name=p["name"], value=r["value"], display=r["display"])


@mcp.tool()
async def mixer(track_index: int, volume: float | None = None, volume_db: float | None = None,
                panning: float | None = None, mute: bool | None = None, solo: bool | None = None,
                sends: dict[str, float] | None = None, track_type: str | None = None,
                disarm: StrictBool = False):
    """Volume 0–1 or volume_db, pan -1..1, sends by index. Disarm a stopped track before firing a scene."""
    if disarm and track_type not in (None, "track"):
        raise ToolError("Only regular tracks can be disarmed")
    r = await send("get_mixer_state", track_index=track_index, track_type=track_type,
                   with_return_ids=True if sends else None)
    clear_arm = disarm and r.get("arm") is True
    if clear_arm or any(v is not None for v in (volume, volume_db, panning, mute, solo, sends)):
        expected, buses = {}, {}
        if clear_arm:
            expected["arm"] = True
        if volume is not None or volume_db is not None:
            expected["volume"] = r["volume"]["value"]
        if panning is not None:
            expected["panning"] = r["panning"]["value"]
        for flag, value in (("mute", mute), ("solo", solo)):
            if value is not None:
                if flag not in r:
                    raise ToolError(f"{flag} unsupported on this track")
                expected[flag] = r[flag]
        if sends is not None:
            expected["sends"] = {}
            for key in sends:
                if not key.isascii() or not key.isdigit() or len(key) > 2 or int(key) >= len(r["sends"]):
                    raise ToolError("Choose an available send by its decimal index")
                before = r["sends"][int(key)]
                if not before.get("return_id"):
                    raise ToolError("Cannot verify the return track. Check Live and reload the updated script.")
                expected["sends"][key] = before["value"]
                buses[key] = before["return_id"]
        r = await send("set_track_mixer", track_index=track_index, target_id=r["target_id"], volume=volume,
                       volume_db=volume_db, panning=panning, mute=mute, solo=solo, sends=sends, track_type=track_type,
                       expected_mixer=expected, expected_return_ids=buses or None,
                       arm=False if clear_arm else None, require_stopped=True if disarm else None)
    return compact(track_index=track_index, track_type=track_type, name=r.get("name"),
                   volume=r["volume"]["value"], level=r["volume"]["display"],
                   panning=r["panning"]["value"], mute=r.get("mute"), solo=r.get("solo"),
                   armed=r.get("arm") if disarm or r.get("arm") else None, sends=[s["value"] for s in r["sends"]])


@mcp.tool()
async def set_tempo(tempo: float):
    """Set BPM and verify the result."""
    return compact(**await send("set_tempo", tempo=tempo))


@mcp.tool()
async def playback(action: Literal["start", "stop", "stop_all_clips", "fire_clip", "stop_clip"],
                   track_index: int | None = None, clip_index: int | None = None):
    """Start and check beat movement, stop, or request a quantized Session clip launch/stop by both indices."""
    if action in ("fire_clip", "stop_clip"):
        if track_index is None or clip_index is None:
            raise ToolError("Specify track_index and clip_index")
        guard = await _target(track_index, clip_index)
        await send(action, track_index=track_index, clip_index=clip_index, **guard)
        return compact(requested=action, track_index=track_index, clip_index=clip_index)
    if action == "start":
        await send("start_playback")
        # Measure after Play is acknowledged. A jump to the start locator alone
        # says nothing about whether the audio clock is actually running.
        first = await send("get_session_info")
        await asyncio.sleep(.18)
        last = await send("get_session_info")
        return compact(is_playing=last["is_playing"], beat=last["current_song_time"],
                       **verification.transport(first, last))
    return compact(**await send("stop_playback" if action == "stop" else action))


@mcp.tool()
async def arrangement(action: Literal["show", "back_to_arrangement", "seek", "locators", "add_locator", "copy_clip"],
                      beat: float | None = None, track_index: int | None = None,
                      clip_index: int | None = None, name: str | None = None, destination_confirmed: StrictBool = False):
    """Seek while stopped, use locators or restore playback. Copy only to a user-confirmed destination (overwrite risk)."""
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
    if not destination_confirmed:
        raise ToolError("Live 9 cannot check for overlapping Arrangement clips. Confirm the destination with the user first.")
    guard = await _target(track_index, clip_index)
    await send("duplicate_session_clip_to_arrangement", track_index=track_index,
               clip_index=clip_index, destination_time=beat, **guard)
    return compact(track_index=track_index, clip_index=clip_index, copied_to=beat, timeline_verified=False)


for module in (composer, palette, saved_set, sound_tools, workflow, verification, production, studio):
    module.register(mcp, send, compact)


def main():
    _enable_progress()
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
