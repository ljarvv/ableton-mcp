"""Read-only saved Set inspection and independent local Session JSON backups."""
import asyncio
from datetime import datetime, timezone
import gzip
import json
import math
import os
from pathlib import Path, PureWindowsPath
import re
import tempfile
from typing import Literal
import xml.etree.ElementTree as ET
import zlib

from mcp.server.fastmcp.exceptions import ToolError

from .composer import _read as _read_notes

MAX_FILE = 16 * 1024 * 1024
MAX_XML = 64 * 1024 * 1024


def _read(path):
    file = Path(path)
    if (not file.is_absolute() or file.suffix.lower() != ".als" or path.startswith(("//", "\\\\"))
            or str(file.resolve()).startswith(("//", "\\\\"))):
        raise ToolError("Supply the absolute local path to a saved .als file")
    if not file.is_file() or file.stat().st_size > MAX_FILE:
        raise ToolError("Select a local .als file up to 16 MiB")
    with file.open("rb") as raw:
        before = os.fstat(raw.fileno())
        with gzip.GzipFile(fileobj=raw) as stream:
            xml = stream.read(MAX_XML + 1)
        after = file.stat()
        if (before.st_ino, before.st_size, before.st_mtime_ns) != (
                after.st_ino, after.st_size, after.st_mtime_ns):
            raise ToolError("The .als file changed while reading. Wait for Live to finish saving.")
    if len(xml) > MAX_XML or b"\x00" in xml or b"<!" in xml:
        raise ToolError("Unsupported Set XML or over 64 MiB expanded")
    root = ET.fromstring(xml, parser=ET.XMLParser(encoding="utf-8"))
    song = root.find("LiveSet")
    if root.tag != "Ableton" or not root.get("Creator", "").startswith("Ableton Live 9.") or song is None:
        raise ToolError("Choose a Set saved by Live 9")
    return song, datetime.fromtimestamp(before.st_mtime, timezone.utc).isoformat(timespec="seconds")


def _value(node, key):
    element = node.find(key)
    return element.get("Value", "")[:256] if element is not None else ""


def _number(raw):
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("Nonfinite beat")
    return value


def _rows(song, view, track_index):
    if view == "locators":
        for marker in song.findall("Locators/Locators/Locator"):
            yield [_number(_value(marker, "Time")), _value(marker, "Name")]
    elif view == "tempo":
        for point in song.iterfind("MasterTrack/DeviceChain/Mixer/Tempo/ArrangerAutomation/Events/FloatEvent"):
            beat = _number(point.get("Time"))
            if beat >= 0:
                yield [beat, _number(point.get("Value"))]
    else:
        tracks = [t for t in song.iterfind("Tracks/*") if t.tag != "ReturnTrack"]
        if track_index is not None and not 0 <= track_index < len(tracks):
            raise ToolError("Saved track index out of range")
        for i, track in enumerate(tracks):
            if track_index is not None and i != track_index:
                continue
            name = _value(track, "Name/EffectiveName") or _value(track, "Name/UserName")
            for clip in track.iterfind("DeviceChain/MainSequencer/*/ArrangerAutomation/Events/*"):
                if clip.tag in ("MidiClip", "AudioClip"):
                    file = _value(clip, "SampleRef/FileRef/Name")
                    yield [i, name, clip.tag[:-4], _number(_value(clip, "CurrentStart")),
                           _number(_value(clip, "CurrentEnd")), _value(clip, "Name"),
                           PureWindowsPath(file).name if file else None]


def _inspect(path, view, track_index, offset, limit):
    if offset < 0 or not 1 <= limit <= 64 or (view != "clips" and track_index is not None):
        raise ToolError("Use offset >= 0, limit 1–64 and track_index only for clips")
    columns = {"clips": "track_index,track,type,start,end,name,source", "tempo": "beat,bpm",
               "locators": "beat,name"}
    try:
        song, modified = _read(path)
        rows, count = [], 0
        for row in _rows(song, view, track_index):
            if offset <= count < offset + limit:
                rows.append(row)
            count += 1
        return dict(source="saved file only", modified_utc=modified,
                    columns=columns[view], rows=rows, count=count,
                    next_offset=offset + limit if offset + limit < count else None)
    except (ValueError, TypeError, OSError, EOFError, zlib.error, ET.ParseError) as exc:
        raise ToolError("Cannot read this saved Live 9 Set. Check its local path and format.") from exc


def _saved_notes(path, placements):
    """Read the requested native timeline placements once. Never follow a media path."""
    try:
        song, modified = _read(path)
        tracks = [t for t in song.iterfind("Tracks/*") if t.tag != "ReturnTrack"]
        result = []
        for index, _, beat in placements:
            clips = []
            if index < len(tracks):
                clips = [clip for clip in tracks[index].iterfind(
                    "DeviceChain/MainSequencer/*/ArrangerAutomation/Events/MidiClip")
                    if abs(_number(_value(clip, "CurrentStart")) - beat) < 1e-5]
            if len(clips) != 1:
                result.append(None)
                continue
            groups = clips[0].find("Notes/KeyTracks")
            if groups is None:
                raise ToolError("Missing MIDI note data in the saved Set")
            notes = []
            for group in groups.findall("KeyTrack"):
                pitch = int(_value(group, "MidiKey"))
                for n in group.iterfind("Notes/MidiNoteEvent"):
                    if n.get("IsEnabled") not in ("true", "false"):
                        raise ToolError("Unsupported saved note format")
                    notes.append((pitch, _number(n.get("Time")), _number(n.get("Duration")),
                                  _number(n.get("Velocity")), n.get("IsEnabled") == "false"))
            result.append(sorted(notes))
        return modified, result
    except (ValueError, TypeError, OSError, EOFError, zlib.error, ET.ParseError) as exc:
        raise ToolError("Cannot read MIDI from the specified saved Live 9 Set") from exc


async def _compare(send, path, placements):
    if not 1 <= len(placements) <= 16 or any(
            len(row) != 3 or any(type(i) is not int or i < 0 for i in row[:2])
            or type(row[2]) not in (float, int) or not 0 <= row[2] <= 1e9 for row in placements):
        raise ToolError("Use 1–16 [track,Session slot,saved Arrangement beat] rows")
    modified, saved = await asyncio.to_thread(_saved_notes, path, placements)
    issues, count = [], 0
    for row, reference in zip(placements, saved):
        index, slot, _ = row
        if reference is None:
            issues.append([row, "missing or ambiguous saved MIDI clip"])
            continue
        address = dict(track_index=index, clip_index=slot)
        identity = await send("get_target_identity", **address)
        if not identity["clip"]:
            issues.append([row, "empty Session slot"])
            continue
        _, notes = await _read_notes(send, address, identity)
        current = sorted((n["pitch"], n["start_time"], n["duration"], n["velocity"], n["mute"])
                         for n in notes)
        if len(current) != len(reference) or any(
                a[0] != b[0] or a[3:] != b[3:] or abs(a[1] - b[1]) > 1e-5 or abs(a[2] - b[2]) > 1e-5
                for a, b in zip(current, reference)):
            issues.append([row, "MIDI differs", len(current), len(reference)])
        else:
            count += len(current)
    return dict(modified_utc=modified, matched_clips=len(placements) - len(issues), matched_notes=count,
                issues=issues, scope="Session vs saved timeline MIDI only. Unsaved status unknown.")


def _write_checkpoint(snapshot, label):
    root = Path.home() / "Documents" / "Ableton MCP Checkpoints"
    root.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix=datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%SZ-"),
                                   dir=root))
    path = folder / ("Session - " + label + ".json")
    payload = json.dumps(snapshot, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    with path.open("xb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    if path.read_bytes() != payload:
        raise ToolError("Checkpoint did not pass file verification")
    return str(path)


def register(mcp, send, compact):
    @mcp.tool()
    async def save_checkpoint(label: str = "Music"):
        """Write a stopped Session JSON checkpoint. Inspect status. Excludes native .als, audio, curves and timeline."""
        if not re.fullmatch(r"[\w -]{1,64}", label) or not label.strip():
            raise ToolError("Use 1–64 letters, numbers, spaces, hyphens or underscores")
        if (await send("get_session_info"))["is_playing"]:
            raise ToolError("Stop playback before taking a full Session checkpoint")
        snapshot = await send("get_session_snapshot", include_notes=True, include_params=True, strict=True)
        if snapshot.get("schema") != "ableton_mcp_snapshot_v2" or snapshot["session"]["is_playing"]:
            raise ToolError("A stopped Live Set with snapshot support is required")
        if snapshot.get("strict") is True and (
                not snapshot.get("set_id") or snapshot.get("include_notes") is not True
                or snapshot.get("include_params") is not True):
            raise ToolError("Incomplete strict checkpoint response. No file saved.")
        clips = [slot["clip"] for track in snapshot["tracks"] for slot in track["clip_slots"] if slot["has_clip"]]
        if any(clip.get("is_recording") for clip in clips):
            raise ToolError("Stop recording before taking a checkpoint")
        for clip in clips:
            if clip.get("is_midi_clip") and (not isinstance(clip.get("notes"), list) or
                                             clip.get("note_count") != len(clip["notes"])):
                raise ToolError("Incomplete MIDI note read. No checkpoint saved.")
        warnings = snapshot.get("omissions") or []
        omitted = max(snapshot.get("omission_count", 0), len(warnings))
        status = "checked"
        if snapshot.get("strict") is not True:
            status = "unverified"
        if omitted:
            status = "partial"
        snapshot["checkpoint_status"] = status
        filename = label.strip() if status == "checked" else status.upper() + " - " + label.strip()
        path = await asyncio.to_thread(_write_checkpoint, snapshot, filename)
        return compact(checkpoint=path, tracks=len(snapshot["tracks"]), clips=len(clips),
                       notes=sum(len(clip.get("notes", [])) for clip in clips),
                       status=status, omissions=omitted or None, examples=warnings[:2] or None,
                       warning="Older script cannot verify completeness. Reload Live after saving."
                       if status == "unverified" else None,
                       native_save="Not performed. Save the Set separately in Live.", format="Session JSON")

    @mcp.tool()
    async def saved_arrangement(path: str, view: Literal["clips", "locators", "tempo"] = "clips",
                                track_index: int | None = None, offset: int = 0, limit: int = 16,
                                compare: list[list] | None = None):
        """Read a local Live 9 .als file. Optional compare [[track,Session slot,saved beat]] checks MIDI against Live."""
        if compare is not None:
            if view != "clips" or track_index is not None or offset or limit != 16:
                raise ToolError("For MIDI comparison use only path and compare")
            return compact(**await _compare(send, path, compare))
        return compact(**await asyncio.to_thread(_inspect, path, view, track_index, offset, limit))
