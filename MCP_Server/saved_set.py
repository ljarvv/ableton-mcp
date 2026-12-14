"""Narrow read-only view of a saved Live 9 Set. No Live calls or media access."""
import asyncio
import gzip
import math
from pathlib import Path, PureWindowsPath
from typing import Literal
import xml.etree.ElementTree as ET
import zlib

from mcp.server.fastmcp.exceptions import ToolError

MAX_FILE = 16 * 1024 * 1024
MAX_XML = 64 * 1024 * 1024


def _read(path):
    file = Path(path)
    if (not file.is_absolute() or file.suffix.lower() != ".als" or path.startswith(("//", "\\\\"))
            or str(file.resolve()).startswith(("//", "\\\\"))):
        raise ToolError("Supply the absolute local path to a saved .als file")
    if not file.is_file() or file.stat().st_size > MAX_FILE:
        raise ToolError("Select a local .als file up to 16 MiB")
    with gzip.open(file, "rb") as stream:
        xml = stream.read(MAX_XML + 1)
    if len(xml) > MAX_XML or b"\x00" in xml or b"<!" in xml:
        raise ToolError("Unsupported Set XML or over 64 MiB expanded")
    root = ET.fromstring(xml, parser=ET.XMLParser(encoding="utf-8"))
    song = root.find("LiveSet")
    if root.tag != "Ableton" or not root.get("Creator", "").startswith("Ableton Live 9.") or song is None:
        raise ToolError("Choose a Set saved by Live 9")
    return song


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
        song = _read(path)
        rows, count = [], 0
        for row in _rows(song, view, track_index):
            if offset <= count < offset + limit:
                rows.append(row)
            count += 1
        return dict(source="saved file only", columns=columns[view], rows=rows, count=count,
                    next_offset=offset + limit if offset + limit < count else None)
    except (ValueError, TypeError, OSError, EOFError, zlib.error, ET.ParseError) as exc:
        raise ToolError("Cannot read this saved Live 9 Set. Check its local path and format.") from exc


def register(mcp, send, compact):
    @mcp.tool()
    async def saved_arrangement(path: str, view: Literal["clips", "locators", "tempo"] = "clips",
                                track_index: int | None = None, offset: int = 0, limit: int = 16):
        """Read a specified local Live 9 .als file. Saved Arrangement clips, locators or tempo events only. Excludes unsaved edits."""
        return compact(**await asyncio.to_thread(_inspect, path, view, track_index, offset, limit))
