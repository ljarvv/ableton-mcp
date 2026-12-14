"""Bounded read-only checks of the actual Session. No transport or full snapshot calls."""
import math
from typing import Any

from mcp.server.fastmcp.exceptions import ToolError
from pydantic import StrictInt


def transport(start, end):
    """Live can report Play even while its audio engine is disabled."""
    if start["is_playing"] != end["is_playing"]:
        return {"transport": "changed"}
    if not end["is_playing"]:
        return {"transport": "stopped"}
    if end["current_song_time"] == start["current_song_time"]:
        return dict(transport="stationary",
                    warning="Play is on but the beat stayed fixed. Check Audio Preferences and external sync.")
    return {"transport": "moving"}


def _index(value):
    return type(value) is int and value >= 0


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def _checks(rows, tracks):
    if len(rows) > 16:
        raise ToolError("Check at most 16 envelopes per request")
    for row in rows:
        if len(row) != 4:
            raise ToolError("Use [track,device_path,parameter,[[beat,value],...]]")
        index, path, control, points = row
        if (not _index(index) or index not in tracks or not _index(control)
                or not isinstance(path, list) or len(path) > 9 or not all(map(_index, path))
                or path and len(path) % 2 == 0):
            raise ToolError("Check the track indices, device paths and parameter indices")
        if (not isinstance(points, list) or not 1 <= len(points) <= 64 or
                any(not isinstance(p, list) or len(p) != 2 or not all(map(_finite, p)) for p in points)):
            raise ToolError("Supply 1–64 finite [beat,expected_value] pairs per envelope")


def register(mcp, send, compact):
    @mcp.tool()
    async def verify_production(track_indices: list[StrictInt], clip_index: StrictInt | None = None,
                                expected_notes: dict[str, StrictInt] | None = None,
                                envelopes: list[list[Any]] | None = None, routing: bool = False):
        """Read devices, mutes and meters on 1–8 tracks. Optional Session slot, note counts by track and [track,path,param,[[beat,value]]] checks. Never plays."""
        if (not 1 <= len(track_indices) <= 8 or len(set(track_indices)) != len(track_indices)
                or not all(map(_index, track_indices))):
            raise ToolError("Use 1–8 unique nonnegative track indices")
        expected = expected_notes or {}
        if (expected or envelopes) and clip_index is None:
            raise ToolError("Supply the Session clip_index for notes and envelopes")
        if clip_index is not None and clip_index < 0:
            raise ToolError("Choose a nonnegative Session slot")
        if any(k not in {str(i) for i in track_indices} or n < 0 for k, n in expected.items()):
            raise ToolError("Use selected track indices as keys and nonnegative note counts")
        _checks(envelopes or [], track_indices)
        start = await send("get_session_info")
        tracks, issues, sampled = [], [], 0
        routes = {}
        for index in track_indices:
            r = await send("get_track_info", track_index=index, offset=clip_index or 0, limit=1)
            track_id = r["target_id"]
            target = dict(track_index=index, target_id=track_id)
            count = None
            clip = clip_id = None
            if clip_index is not None:
                clip = next((s["clip"] for s in r["clip_slots"]
                             if s["index"] == clip_index and s["has_clip"]), None)
                if not clip:
                    issues.append([index, "empty slot"])
                elif r["is_midi_track"]:
                    n = await send("get_notes", **target, location="session", clip_index=clip_index, limit=1)
                    count = n["count"]
                    clip_id = n["target_id"]
                elif str(index) in expected:
                    issues.append([index, "audio clip has no MIDI notes"])
                if count is not None and expected.get(str(index), count) != count:
                    issues.append([index, "note count", expected[str(index)], count])
            if routing:
                io = await send("get_track_routing", **target)
                routes[str(index)] = [io.get("input_type"), io.get("output_type"), io.get("output_channel")]
                if not io.get("output_type"):
                    issues.append([index, "output route unavailable"])
            for track, path, param, points in envelopes or []:
                if track != index:
                    continue
                if not clip:
                    issues.append([index, path, param, "skipped envelope on empty slot"])
                    continue
                e = await send("get_clip_automation", **target, clip_index=clip_index,
                               device_path=path, parameter_index=param, beats=[p[0] for p in points],
                               clip_id=clip_id)
                clip_id = e["edit_key"][2]
                if len(e["samples"]) != len(points):
                    raise ToolError("Incomplete envelope samples")
                misses = [(beat, value, actual) for (beat, value), (_, actual) in zip(points, e["samples"])
                          if not math.isclose(value, actual, rel_tol=1e-5, abs_tol=1e-6)]
                if misses:
                    issues.append([index, path, param, "envelope mismatch", len(misses), misses[0]])
                sampled += len(points)
            meter = r.get("output_meter_level")
            flags = [key for key in ("mute", "solo", "arm") if r.get(key)]
            tracks.append([index, r["name"], count, [d["name"] for d in r["devices"][:12]],
                           len(r["devices"]), flags, round(meter, 5) if meter is not None else None])
        end = await send("get_session_info")
        return compact(columns="track,name,session_notes,devices_first12,total,flags,meter",
                       tracks=tracks, clip_index=clip_index, issues=issues, **transport(start, end),
                       master_meter=end.get("master_track", {}).get("output_meter_level") if end["is_playing"] else None,
                       envelope_samples=sampled or None, routing=routes or None,
                       route_columns="in,out,channel" if routes else None)
