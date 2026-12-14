"""Beat-based pattern generation and guarded clip transforms outside Live."""

import hashlib
import json
import math
import random
from typing import Any, Literal

from mcp.server.fastmcp.exceptions import ToolError
from pydantic import StrictFloat, StrictInt

from .midi_preview import transform_notes


FIELDS = ("pitch", "start_time", "duration", "velocity", "mute")
LIMIT = 4096
LANE_KEYS = frozenset(str(i) for i in range(128))


def _require(condition, message):
    if not condition:
        raise ToolError(message)


def _pitches(values):
    _require(len(values) <= 128 and all(type(p) is int and 0 <= p <= 127 for p in values)
             and len(set(values)) == len(values), "Use distinct integer MIDI pitches 0–127")


def _pattern(lanes, chords, arp, beats, step, gate, velocity, swing, timing_std, velocity_std, seed, strum):
    _require(.01 <= beats <= 65536 and .01 <= step <= beats and 0 < gate <= 1,
             "Use .01–65536 beats, .01 ≤ step ≤ beats, gate greater than 0 and at most 1")
    _require(1 <= velocity <= 127 and 50 <= swing <= 75, "Use velocity 1–127 and swing 50–75")
    _require(0 <= timing_std <= step / 4 and 0 <= velocity_std <= 50,
             "Use timing_std up to step/4 in beats and velocity_std 0–50")
    _require(arp == "block" or chords, "Arpeggios need chords")
    _require(not strum or (arp == "block" and chords and abs(strum) < beats / len(chords)),
             "Strum needs block chords and a delay shorter than each chord")
    _require(len(lanes) <= 128 and len(chords) <= LIMIT, "Too many lanes or chords")
    rng = random.Random(seed)
    notes = []
    onsets = set()
    steps = round(beats / step)
    if lanes or arp != "block":
        _require(1 <= steps <= LIMIT and math.isclose(steps * step, beats, abs_tol=1e-7),
                 "Choose a step that divides beats into 1–4096 whole steps")

    def grid(i):
        # Leave the final boundary fixed, including on odd grids.
        return beats if i == steps else (i + (swing / 50 - 1 if i % 2 else 0)) * step

    def hit(pitch, start, end, level):
        _require(len(notes) < LIMIT, "Split this pattern into clips of at most 4096 notes")
        _require((pitch, start) not in onsets, "Two hits on the same pitch and step. Separate the parts.")
        onsets.add((pitch, start))
        width = end - start
        if timing_std:
            bound = min(width * .3, timing_std * 2.5)
            start = max(0., start + max(-bound, min(bound, rng.gauss(0, timing_std))))
        if velocity_std:
            level += round(rng.gauss(0, velocity_std))
        notes.append(dict(pitch=pitch, start_time=start, duration=min(width * gate, beats - start),
                          velocity=max(1, min(127, level)), mute=False))

    levels = {"x": velocity, "X": velocity + 24, "g": round(velocity * .45)}
    for key, lane in sorted(lanes.items()):
        _require(key in LANE_KEYS, "Lane keys must be MIDI pitches 0–127")
        _require(len(lane) <= 2 * LIMIT, "Step lane too long")
        pattern = lane.replace(" ", "").replace("|", "")
        _require(0 < len(pattern) <= steps and set(pattern) <= set(".xXg"),
                 f"Lane {key} needs 1–{steps} steps using . x X g")
        for i in range(steps):
            symbol = pattern[i % len(pattern)]
            if symbol != ".":
                hit(int(key), grid(i), grid(i + 1), levels[symbol])

    if arp != "block":
        _require(steps % len(chords) == 0, "Each arpeggio chord needs an equal whole number of steps")
    for index, chord in enumerate(chords):
        _pitches(chord)
        if not chord:
            continue  # Explicit rest.
        if arp == "block":
            _require((len(chord) - 1) * abs(strum) < beats / len(chords), "Strum exceeds chord length")
            for j, pitch in enumerate(sorted(chord, reverse=strum < 0)):
                start = beats * index / len(chords) + j * abs(strum)
                hit(pitch, start, beats * (index + 1) / len(chords), velocity)
        else:
            order = sorted(chord, reverse=arp == "down")
            if arp == "updown":
                order += order[-2:0:-1]
            size = steps // len(chords)
            for j in range(size):
                i = index * size + j
                pitch = rng.choice(order) if arp == "random" else order[j % len(order)]
                hit(pitch, grid(i), grid(i + 1), velocity)

    _require(notes, "Supply at least one sounding lane step or chord")
    # Keep each hit distinct even when humanization pushes consecutive notes closer.
    notes.sort(key=lambda n: (n["start_time"], n["pitch"]))
    following = {}
    for n in reversed(notes):
        pitch = n["pitch"]
        spacing = following.get(pitch, beats) - n["start_time"]
        _require(spacing > 1e-6, "Simultaneous hits on the same pitch. Separate the parts.")
        n["duration"] = min(n["duration"], spacing)
        _require(n["duration"] >= 1e-4, "Note too short. Increase gate or step.")
        following[pitch] = n["start_time"]
    return notes


async def _identity(send, indices, set_id, midi=True):
    identity = await send("get_target_identity", **indices, with_clip_info=True,
                          **({"set_id": set_id} if set_id else {}))
    clip = identity["clip"]
    if "is_midi_track" not in identity:
        # The 1.10 surface has track/slot/clip identities but no combined metadata.
        track = await send("get_track_info", track_index=indices["track_index"],
                           offset=indices["clip_index"], limit=1)
        slot = track["clip_slots"][0] if track["clip_slots"] else None
        _require(track["target_id"] == identity["target_id"] and bool(clip) == bool(slot),
                 "Track or slot changed. Preview again.")
        identity["is_midi_track"] = track["is_midi_track"]
        if clip:
            clip.update(length=slot["clip"]["length"], is_recording=slot["clip"]["is_recording"])
    if midi:
        _require(identity["is_midi_track"] and (not clip or clip.get("is_midi_clip", True)),
                 "Select a MIDI track and MIDI clip")
    if set_id:
        _require(not identity.get("is_frozen"), "Unfreeze the target track before editing")
    if clip:
        _require(not clip.get("is_recording"), "Stop clip recording before continuing")
    return identity


async def _target(send, indices):
    identity = await _identity(send, indices, None)
    clip = identity["clip"]
    return identity, clip and clip["length"]


async def _read(send, indices, identity, zero_start_length=None):
    """Page a single revision, with Live rechecking both identities on every page."""
    address = dict(**indices, location="session", target_id=identity["target_id"], slot_id=identity["slot_id"],
                   clip_id=identity["clip"]["target_id"])
    if zero_start_length is not None:
        address["zero_start_length"] = zero_start_length
    notes = []
    while True:
        r = await send("get_notes", **address, offset=len(notes), limit=512)
        _require(r["count"] <= LIMIT, "Use targeted modify_notes for clips over 4096 notes")
        _require(r.get("revision") and r["track_id"] == address["target_id"]
                 and r["target_id"] == address["clip_id"]
                 and (not notes or address["revision"] == r["revision"]),
                 "Clip changed or missing Live 9 revision. Preview again.")
        if zero_start_length is not None:
            _require(not r.get("loop_start"), "Use a zero-start MIDI clip")
        address["revision"] = r["revision"]
        notes.extend(r["notes"])
        if len(notes) == r["count"]:
            return address, notes
        _require(r["notes"] and len(notes) < r["count"] and r.get("next_offset") == len(notes),
                 "Incomplete note page. Inspect the clip before editing.")


def _preview(compact, identity, address, beats, notes, commit):
    # Stateless preview. A changed destination, source revision, or outcome invalidates the key.
    data = json.dumps([identity, address, beats, notes], sort_keys=True, allow_nan=False)
    key = hashlib.sha256(data.encode()).hexdigest()[:20]
    if commit is not None:
        _require(commit == key, "Preview no longer matches the clip or pattern. Preview again.")
        return None
    return compact(preview=len(notes), beats=beats, commit=key if notes else None,
                   columns=",".join(FIELDS), first=[[n[k] for k in FIELDS] for n in notes[:8]])


def _matches(actual, wanted):
    if len(actual) != len(wanted):
        return False
    for a, b in zip(actual, wanted):
        if any(a[k] != b[k] for k in ("pitch", "velocity", "mute")):
            return False
        if any(not math.isclose(a[k], b[k], abs_tol=1e-6, rel_tol=2e-7)
               for k in ("start_time", "duration")):
            return False
    return True


def _changes(notes, ops, pitches, beats, timing, start, end):
    if pitches is not None:
        _pitches(pitches)
    lower = -math.inf if start is None else start
    upper = math.inf if end is None else end
    _require(lower < upper and all(x is None or math.isfinite(x) for x in (start, end)),
             "Use finite beat positions with start before end")
    selected = [n for n in notes if not n["mute"] and lower <= n["start_time"] < upper
                and (pitches is None or n["pitch"] in pitches)]
    _require(selected and ops, "Supply operations and select at least one unmuted note")
    if timing or ops.get("articulation"):
        _require(all(0 <= n["start_time"] < beats for n in selected),
                 "Use a zero-start loop with all selected notes inside its length")
    transpose = ops.get("transpose", 0)
    _require(type(transpose) is int and all(0 <= n["pitch"] + transpose <= 127 for n in selected),
             "Transpose must be whole semitones and keep pitches in 0–127")
    try:
        result = transform_notes(selected, ops, beats)
    except (ValueError, TypeError, OverflowError, KeyError, ZeroDivisionError) as error:
        raise ToolError(f"Invalid transform. {error}") from error
    originals = {n["note_id"]: n for n in notes}
    changed, edits = [], []
    for n in result:
        old = originals[n["note_id"]]
        # midi_preview rounds every output time and limits durations. A velocity
        # or tuning edit must leave the original tuple's timing exactly intact.
        for field, enabled in (("start_time", timing), ("duration", ops.get("articulation"))):
            if not enabled or n[field] == round(old[field], 4):
                n[field] = old[field]
        delta = {k: n[k] for k in FIELDS if n[k] != old[k]}
        if delta:
            edits.append(dict(note_id=n["note_id"], **delta))
            changed.append(n)
            originals[n["note_id"]] = n
    last_end = {}
    for n in sorted(originals.values(), key=lambda n: n["start_time"]):
        _require(n["start_time"] >= last_end.get(n["pitch"], -math.inf) - 1e-7,
                 "Same-pitch overlap. Shorten the notes or change the transform.")
        last_end[n["pitch"]] = n["start_time"] + n["duration"]
    return changed, edits


def register(mcp, send, compact):
    @mcp.tool()
    async def compose_pattern(track_index: StrictInt, clip_index: StrictInt,
                              lanes: dict[str, str] | None = None, chords: list[list[StrictInt]] | None = None,
                              arp: Literal["block", "up", "down", "updown", "random"] = "block",
                              beats: StrictFloat = 4., step: StrictFloat = .25, gate: StrictFloat = .8,
                              velocity: StrictInt = 96, swing: StrictFloat = 50., timing_std: StrictFloat = 0.,
                              velocity_std: StrictFloat = 0., seed: StrictInt = 0, strum: StrictFloat = 0.,
                              commit: str | None = None):
        """Preview in an empty Session slot or empty zero-start MIDI clip. Repeat with returned commit to write.
        Repeating lanes {"36":"X...x...","38":"..g.X..."} use . rest, x hit, X accent, g ghost.
        Equal-time voiced chords [[60,64,67],[57,60,64]], [] rest. Strum delays block voices by beats,
        negative descends. 7/8 = 3.5 beats. Gate (0,1], swing 50–75% on alternate steps.
        Seeded timing_std in beats. Use actual drum pad pitches."""
        notes = _pattern(lanes or {}, chords or [], arp, beats, step, gate, velocity,
                         swing, timing_std, velocity_std, seed, strum)
        indices = dict(track_index=track_index, clip_index=clip_index)
        identity, length = await _target(send, indices)
        address = indices
        if identity["clip"]:
            _require(math.isclose(length, beats, abs_tol=1e-6), f"Match this clip's {length} beats")
            address, existing = await _read(send, indices, identity, beats)
            _require(not existing, "Clip has notes. Choose an empty slot or use transform_clip.")
        preview = _preview(compact, identity, address, beats, notes, commit)
        if preview:
            return preview
        try:
            if not identity["clip"]:
                created = await send("create_clip", **indices, length=beats, target_id=identity["target_id"],
                                     slot_id=identity["slot_id"])
                # Bind every later command to the object that Live created.
                # A same-length replacement in the same slot is not ours.
                _require(created.get("target_id") and math.isclose(created["length"], beats, abs_tol=1e-6),
                         "Created clip could not be verified. Check the installed Remote Script.")
                identity = dict(identity, clip=created)
                address, existing = await _read(send, indices, identity, beats)
                _require(not existing, "New clip already contains notes")
            await send("add_notes_to_clip", **address, notes=notes)
            _, written = await _read(send, indices, identity, beats)
            _require(_matches(written, notes), "Note readback mismatch")
        except Exception as error:
            raise ToolError(f"{error}. Inspect the slot before retrying. The write may be partial.") from error
        return compact(**indices, added=len(notes), verified=True)

    @mcp.tool()
    async def transform_clip(track_index: StrictInt, clip_index: StrictInt, ops: dict[str, Any],
                             pitches: list[StrictInt] | None = None, start: StrictFloat | None = None,
                             end: StrictFloat | None = None, commit: str | None = None):
        """Preview unmuted Session notes by pitch and onset [start,end). Repeat with returned commit to apply.
        Ops e.g. {"transpose":2,"scale":{"root":"D","name":"dorian"},"quantize":{"grid":0.25,"strength":0.7},
        "swing":{"percent":56},"offset":0.01,"velocity":{"multiply":0.9},"articulation":{"mode":"legato"},
        "humanize":{"timing_std":0.005,"velocity_std":4,"seed":2}}. Timing wraps in zero-start loops."""
        indices = dict(track_index=track_index, clip_index=clip_index)
        identity, length = await _target(send, indices)
        _require(identity["clip"], "Choose a Session MIDI clip")
        timing = any(ops.get(k) is not None for k in ("quantize", "swing", "offset", "role_offsets"))
        timing = timing or bool(isinstance(ops.get("humanize"), dict) and ops["humanize"].get("timing_std"))
        expected = length if timing or ops.get("articulation") else None
        address, notes = await _read(send, indices, identity, expected)
        changed, edits = _changes(notes, ops, pitches, length, timing, start, end)
        preview = _preview(compact, identity, address, length, changed, commit)
        if preview:
            return preview
        _require(edits, "No changed notes")
        r = await send("modify_notes", **address, notes=edits)
        _require(r.get("verified") and r["modified_count"] == len(edits) and r["clip_id"] == address["clip_id"],
                 "Edit not verified. Inspect this clip before retrying.")
        return compact(**indices, modified=len(edits), verified=True)
