"""Bounded multi-track Session work and optional, explicitly confirmed Arrangement copies."""
import math
import random
from statistics import median
from typing import Any, Literal

from mcp.server.fastmcp.exceptions import ToolError
from pydantic import StrictBool, StrictFloat, StrictInt

from .composer import FIELDS, LIMIT, _identity, _pattern, _pitches, _read, _require
from .previews import PreviewCache, check_stopped


def _index(n):
    return type(n) is int and n >= 0


def _number(n):
    return type(n) in (int, float) and -1e9 <= n <= 1e9


def _indices(track, clip):
    _require(_index(track) and _index(clip), "Specify nonnegative track_index and clip_index")
    return dict(track_index=track, clip_index=clip)


async def _host(send, beat=None, confirmed=None):
    if beat is not None:
        _require(0 <= beat <= 1e9 and confirmed is True,
                 "Confirm the destination first. Live 9 cannot detect Arrangement overlaps.")
    else:
        _require(not confirmed, "Supply arrangement_beat for a confirmed timeline copy")
    info = await send("get_script_info")
    if beat is not None:
        _require(info["host_features"].get("copy_to_arrangement"), "Arrangement copy unsupported")
    return info.get("set_id")


def _preview(cache, kind, args, state):
    if not state[0]:
        return {"warning": "Preview only. Reload Remote Script 1.11.0 for edits."}
    return {"commit": cache.issue(kind, args, state)}


def _address(indices, identity, set_id):
    address = dict(**indices, target_id=identity["target_id"], slot_id=identity["slot_id"])
    if set_id:
        address["set_id"] = set_id
    if identity["clip"]:
        address["clip_id"] = identity["clip"]["target_id"]
    return address


def _part_notes(part, beats):
    options = dict(step=.25, gate=.8, velocity=96, swing=50., timing_std=0.,
                   velocity_std=0., seed=0, strum=0.)
    controls = {"track_index", "name"}
    if "notes" not in part:
        _require(not set(part) - controls - set(options) - {"lanes", "chords", "arp"},
                 "Unknown field. Use compose_pattern controls or notes.")
        lanes, chords, arp = part.get("lanes", {}), part.get("chords", []), part.get("arp", "block")
        _require(isinstance(lanes, dict) and all(isinstance(lane, str) for lane in lanes.values())
                 and isinstance(chords, list) and all(isinstance(c, list) for c in chords)
                 and arp in ("block", "up", "down", "updown", "random"), "Invalid lanes, chords or arp")
        options.update({k: part[k] for k in options if k in part})
        _require(all(_number(x) for x in options.values()) and type(options["velocity"]) is int
                 and type(options["seed"]) is int, "Use numeric options, integer velocity and seed")
        return _pattern(lanes, chords, arp, beats, **options)

    rows = part["notes"]
    _require(not set(part) - controls - {"notes"} and isinstance(rows, list) and 1 <= len(rows) <= LIMIT,
             "Use either pattern controls or 1–4096 explicit notes per part")
    notes = []
    for row in rows:
        _require(isinstance(row, list) and len(row) in (4, 5)
                 and _index(row[0]) and row[0] < 128 and _number(row[1]) and 0 <= row[1] < beats
                 and _number(row[2]) and row[2] > 0 and row[1] + row[2] <= beats + 1e-9
                 and _index(row[3]) and 1 <= row[3] <= 127 and (len(row) == 4 or type(row[4]) is bool),
                 "Use [pitch,start,duration,velocity,optional mute] inside the section")
        notes.append(dict(zip(FIELDS, row + [False])))
    notes.sort(key=lambda n: (n["start_time"], n["pitch"]))
    ends = {}
    for n in notes:
        _require(n["start_time"] >= ends.get(n["pitch"], 0) - 1e-9, "Same-pitch notes overlap")
        ends[n["pitch"]] = n["start_time"] + n["duration"]
    return notes


async def _write_part(send, indices, identity, notes, beats, name, set_id):
    addr = _address(indices, identity, set_id)
    created = await send("create_clip", **addr, length=beats, read_revision=True, require_stopped=True)
    _require(created.get("target_id") and math.isclose(created["length"], beats, abs_tol=1e-6),
             "Created clip could not be verified")
    _require(created.get("revision") and created.get("count") == 0, "Cannot verify empty new clip")
    addr.update(clip_id=created["target_id"], location="session", zero_start_length=beats,
                revision=created["revision"])
    result = await send("add_notes_to_clip", **addr, notes=notes, require_stopped=True)
    _require(result.get("verified") and result.get("revision") and result["note_count"] == len(notes),
             "Note readback not verified")
    addr["revision"] = result["revision"]
    if name is not None:
        renamed = await send("set_clip_name", **addr, name=name, require_stopped=True)
        _require(renamed.get("name") == name, "Clip rename could not be verified")
    return addr


async def _copy(send, addresses, beat, accepted):
    if beat is None:
        return
    for addr in addresses:
        result = await send("duplicate_session_clip_to_arrangement", **addr, destination_time=beat,
                            require_stopped=True)
        _require(result.get("success") and result.get("track_index") == addr["track_index"]
                 and result.get("destination_time") == beat, "Timeline copy not acknowledged")
        accepted.append(addr["track_index"])


def _partial(compact, phase, done, accepted, error):
    return ToolError(compact(phase=phase, completed=done, copies_accepted=accepted or None,
                             message=f"{error}. Outcome may be partial. Inspect Live before retrying."))


def _validate_envelopes(envelopes, beat, overwrite):
    _require(envelopes and len(envelopes) <= 16, "Supply 1–16 envelopes")
    seen, tracks = set(), {}
    for env in envelopes:
        _require(set(env) == {"track_index", "clip_index", "device_path", "parameter_index", "steps"},
                 "Each envelope needs track_index, clip_index, device_path, parameter_index and steps")
        track, slot = env["track_index"], env["clip_index"]
        _indices(track, slot)
        path, parameter, steps = env["device_path"], env["parameter_index"], env["steps"]
        _require(isinstance(path, list) and (not path or len(path) in (1, 3, 5, 7, 9))
                 and all(_index(i) for i in path) and _index(parameter), "Invalid device path or parameter")
        key = (track, slot, tuple(path), parameter)
        _require(key not in seen, "Combine steps for the same parameter into one envelope")
        if beat is not None:
            _require(tracks.setdefault(track, slot) == slot, "Only one timeline copy per track at a beat")
        _require(overwrite or all(k[:2] != key[:2] for k in seen),
                 "Live 9 detects automation per clip. Multiple envelopes on one clip require overwrite consent.")
        seen.add(key)
        _require(isinstance(steps, list) and 1 <= len(steps) <= 32, "Supply 1–32 steps per envelope")
        previous = -math.inf
        for row in steps:
            _require(isinstance(row, list) and len(row) == 3 and all(_number(x) for x in row)
                     and row[1] > 0 and row[0] >= previous - 1e-9,
                     "Use ordered non-overlapping [start,duration,value] steps")
            previous = row[0] + row[1]


async def _envelope_state(send, envelopes, set_id, overwrite):
    targets, snapshots = {}, []
    for env in envelopes:
        indices = _indices(env["track_index"], env["clip_index"])
        key = tuple(indices.values())
        if key not in targets:
            identity = await _identity(send, indices, set_id, midi=False)
            _require(identity["clip"], "Use an occupied Session slot")
            addr = _address(indices, identity, set_id)
            if identity["is_midi_track"]:
                page = await send("get_notes", **addr, location="session", limit=1)
                _require(page.get("revision"), "Cannot verify this MIDI clip on this host")
                addr.update(location="session", revision=page["revision"])
            targets[key] = addr
        addr = targets[key]
        samples = [x for start, length, _ in env["steps"] for x in (start, start + length / 2)]
        r = await send("get_clip_automation", **addr, device_path=env["device_path"], with_status=True,
                       parameter_index=env["parameter_index"], beats=samples)
        _require(r["edit_key"][0] == addr["target_id"] and r["edit_key"][2] == addr["clip_id"],
                 "Target changed during preview")
        _require(r["automation"] != 2, "Automation overridden. Review it in Live.")
        _require(r.get("enabled", True), "Parameter disabled or mapped to a macro")
        _require(overwrite or not r["overwrite_required"], "Confirm overwrite of existing automation first")
        _require(addr.setdefault("expected_beats", r["beats"]) == r["beats"], "Clip markers changed")
        if set_id and not env["device_path"] and env["parameter_index"] >= 2:
            # Mixer sends follow return-track order. An unchanged parameter can target a new bus.
            _require(r.get("return_id"), "Cannot verify send destination. Check returns and reload the Remote Script.")
        start, end = r["beats"]
        lo, hi = r["range"]
        for t, length, value in env["steps"]:
            _require(start <= t and t + length <= end + 1e-9 and lo <= value <= hi and
                     (not r["quantized"] or value == int(value)), "Step outside clip or parameter range")
        snapshots.append(r)
    return targets, snapshots


def _selection(notes, pitches, start, end):
    if pitches is not None:
        _pitches(pitches)
    _require((start is None or _number(start)) and (end is None or _number(end))
             and (start is None or end is None or start < end), "Use finite start before end")
    return [n for n in notes if not n["mute"] and (pitches is None or n["pitch"] in pitches)
            and (start is None or n["start_time"] >= start)
            and (end is None or n["start_time"] < end)]


def _summary(notes):
    if not notes:
        return dict(notes=0)
    durations = [n["duration"] for n in notes]
    velocities = [n["velocity"] for n in notes]
    overlaps = gaps = 0
    sounding_until = None
    for note in notes:
        onset = note["start_time"]
        if sounding_until is not None:
            overlaps += onset < sounding_until - 1e-6
            gaps += onset > sounding_until + 1e-6
        sounding_until = max(sounding_until or onset, onset + note["duration"])
    return dict(notes=len(notes), median_beats=round(median(durations), 5),
                under_half_beat=sum(t < .5 for t in durations), gaps=gaps, overlaps=overlaps,
                velocity=[min(velocities), max(velocities)])


def _humanize(notes, selected, style, amount, seed, length, start, end):
    """Phrase adjacent notes together. Preserve rests and never wrap an early beat."""
    if amount == 0:
        return [], selected
    rng = random.Random(seed)
    # timing range, velocity range, per-string spread, max distance to connect, overlap
    jitter, dynamics, spread, reach, overlap = {
        "guitar": (.021, 9, .033, 1.5, .026),
        "bass": (.012, 6, 0, 1., -.035),
        "keys": (.015, 7, .013, 2., .033),
        "lead": (.016, 5, 0, 1.5, .055),
        "drums": (.023, 12, 0, 0, 0),
    }[style]
    chosen = {n["note_id"] for n in selected}
    _require(all(0 <= n["start_time"] < length for n in selected), "Select notes inside the loop")
    lower, upper = max(0., start or 0.), min(length, length if end is None else end)
    adjusted = [n.copy() for n in notes]
    # Anchor each chord's first attack and spread the remaining voices.
    groups = []
    for n in adjusted:
        if n["note_id"] not in chosen:
            continue
        if not groups or n["start_time"] - groups[-1][0]["start_time"] > .01:
            groups.append([])
        groups[-1].append(n)
    previous = {}
    prior = None
    for k, group in enumerate(groups):
        delta = amount * rng.uniform(-jitter, jitter)
        # Keep very fast lines in order and limit the strum to the space before the next onset.
        onset = group[0]["start_time"]
        first = max(lower, onset - .3 * (onset - prior)) if prior is not None else lower
        next_onset = groups[k + 1][0]["start_time"] if k + 1 < len(groups) else upper
        last = min(upper - .0001, onset + .65 * (next_onset - onset))
        prior = onset
        for j, n in enumerate(group):
            t = n["start_time"]
            offset = delta + min(j * spread, .16) * amount
            n["start_time"] = max(first, min(t + offset, last))
            n["velocity"] = max(1, min(127, n["velocity"] + round(amount * rng.uniform(-dynamics, dynamics))))
    # Fixed muted and unselected notes are barriers. A collision never moves a fixed note.
    for n in adjusted:
        p = n["pitch"]
        if p in previous:
            old = previous[p]
            if old["note_id"] not in chosen and n["note_id"] in chosen:
                n["start_time"] = max(n["start_time"], old["start_time"] + old["duration"])
            _require(n["start_time"] > old["start_time"], "Timing crosses another note. Reduce amount.")
        previous[p] = n
    for j, group in enumerate(groups):
        for n in group:
            if not reach or j + 1 == len(groups):
                continue
            interval = groups[j + 1][0]["start_time"] - n["start_time"]
            if 0 < interval <= reach:
                n["duration"] += max(0, interval + overlap - n["duration"]) * amount
    following = {}
    for n in reversed(adjusted):
        p, t = n["pitch"], n["start_time"]
        if n["note_id"] in chosen:
            cap = following.get(p, length) - t
            _require(cap >= .0001 and t < upper, "Timing collides with a note or loop end. Reduce amount.")
            n["duration"] = min(n["duration"], cap)
        following[p] = t
    changes = []
    for old, new in zip(notes, adjusted):
        delta = {k: new[k] for k in ("start_time", "duration", "velocity") if old[k] != new[k]}
        if delta:
            changes.append(dict(note_id=old["note_id"], **delta))
    sounding = sorted([n for n in adjusted if n["note_id"] in chosen], key=lambda n: n["start_time"])
    return changes, sounding


def register(mcp, send, compact):
    previews = PreviewCache()

    async def take(kind, commit, **args):
        if commit is not None:
            await check_stopped(send)
        return previews.take(kind, commit, args)

    @mcp.tool()
    async def write_arrangement_section(parts: list[dict[str, Any]] | None = None,
                                        clip_index: StrictInt | None = None, beats: StrictFloat | None = None,
                                        arrangement_beat: StrictFloat | None = None,
                                        destination_confirmed: StrictBool | None = None,
                                        commit: str | None = None):
        """Preview up to 8 MIDI parts in empty Session slots at clip_index. Each has track_index,
        optional name, and notes [[pitch,start,duration,velocity]] or compose_pattern controls.
        Set arrangement_beat only with destination_confirmed for overwrite risk. Submit commit alone to apply."""
        kind = "section"
        a, expected = await take(kind, commit, parts=parts, clip_index=clip_index, beats=beats,
                                 arrangement_beat=arrangement_beat, destination_confirmed=destination_confirmed)
        parts, clip_index, beats = a["parts"], a["clip_index"], a["beats"]
        _require(parts and len(parts) <= 8 and beats is not None and .01 <= beats <= 65536,
                 "Supply 1–8 parts and a section length of .01–65536 beats")
        plans, ids = {}, []
        total = 0
        for part in parts:
            track = part.get("track_index")
            idx = _indices(track, clip_index)
            _require(track not in plans, "Use one part per track")
            name = part.get("name")
            _require(name is None or (isinstance(name, str) and 1 <= len(name) <= 256), "Invalid clip name")
            notes = _part_notes(part, beats)
            total += len(notes)
            _require(total <= LIMIT, "Split the section into at most 4096 notes per request")
            plans[track] = (idx, notes, name)
        beat = a["arrangement_beat"]
        sid = await _host(send, beat, a["destination_confirmed"])
        for idx, notes, name in plans.values():
            identity = await _identity(send, idx, sid)
            _require(not identity["clip"], f"Session slot occupied on track {idx['track_index']}")
            ids.append(identity)
        state = [sid, ids]
        if expected is None:
            return compact(**_preview(previews, kind, a, state), clip_index=clip_index, beats=beats,
                           parts=[[i, ids[k]["name"], len(plan[1])] for k, (i, plan) in enumerate(plans.items())],
                           arrangement_beat=beat)
        previews.check(expected, state)
        addresses, done, accepted = [], [], []
        try:
            for (track, (idx, notes, name)), identity in zip(plans.items(), ids):
                phase = f"Session track {track}, slot {clip_index}"
                addresses.append(await _write_part(send, idx, identity, notes, beats, name, sid))
                done.append(track)
            phase = "Arrangement copy"
            await _copy(send, addresses, beat, accepted)
        except Exception as error:
            raise _partial(compact, phase, done, accepted, error) from error
        return compact(tracks=done, clip_index=clip_index, verified_notes=total,
                       copies_accepted=accepted or None, arrangement_beat=beat)

    @mcp.tool()
    async def automate_section(envelopes: list[dict[str, Any]] | None = None, overwrite: StrictBool | None = None,
                               arrangement_beat: StrictFloat | None = None,
                               destination_confirmed: StrictBool | None = None, commit: str | None = None):
        """Preview 1–16 Session envelopes with track_index, clip_index, device_path ([] mixer),
        parameter_index, steps [[beat,duration,value]]. Confirm overwrite of existing curves and
        destination_confirmed for optional timeline copies. Submit commit alone to apply."""
        a, expected = await take("automation", commit, envelopes=envelopes, overwrite=overwrite,
                                 arrangement_beat=arrangement_beat, destination_confirmed=destination_confirmed)
        envelopes, beat, overwrite = a["envelopes"], a["arrangement_beat"], bool(a["overwrite"])
        _validate_envelopes(envelopes, beat, overwrite)
        sid = await _host(send, beat, a["destination_confirmed"])
        targets, snapshots = await _envelope_state(send, envelopes, sid, overwrite)
        state = [sid, list(targets.values()), snapshots]
        if expected is None:
            return compact(**_preview(previews, "automation", a, state), arrangement_beat=beat,
                           columns="track,slot,device_path,param,name,steps",
                           envelopes=[[e["track_index"], e["clip_index"], e["device_path"],
                                       e["parameter_index"], s["parameter"], len(e["steps"])]
                                      for e, s in zip(envelopes, snapshots)])
        previews.check(expected, state)
        done, accepted = [], []
        count = 0
        try:
            for j, (env, snapshot) in enumerate(zip(envelopes, snapshots)):
                key = (env["track_index"], env["clip_index"])
                phase = f"Envelope {j}, track {key[0]}, slot {key[1]}"
                _, device, _, param = snapshot["edit_key"]
                result = await send("write_clip_automation", **targets[key], device_id=device, parameter_id=param,
                                    parameter_index=env["parameter_index"], device_path=env["device_path"],
                                    expected_return_id=snapshot.get("return_id"),
                                    expected_samples=snapshot["samples"], require_stopped=True,
                                    steps=env["steps"], overwrite=overwrite)
                _require(result.get("verified_midpoints") == len(env["steps"]), "Incomplete step check")
                count += result["verified_midpoints"]
                done.append(j)
            phase = "Arrangement copy"
            await _copy(send, targets.values(), beat, accepted)
        except Exception as error:
            raise _partial(compact, phase, done, accepted, error) from error
        return compact(envelopes=len(done), verified_midpoints=count, copies_accepted=accepted or None,
                       arrangement_beat=beat)

    @mcp.tool()
    async def analyze_performance(track_index: StrictInt | list[StrictInt], clip_index: StrictInt,
                                  pitches: list[StrictInt] | None = None,
                                  start: StrictFloat | None = None, end: StrictFloat | None = None):
        """Read unmuted Session phrasing over [start,end) for up to 8 tracks.
        Overlaps include chords. Gaps count rests. Velocity is min/max."""
        tracks = track_index if isinstance(track_index, list) else [track_index]
        _require(1 <= len(tracks) <= 8 and len(set(tracks)) == len(tracks), "Choose 1–8 distinct tracks")
        result = []
        for track in tracks:
            indices = _indices(track, clip_index)
            identity = await _identity(send, indices, None)
            _require(identity["clip"], f"Select a Session MIDI clip on track {track}")
            _, notes = await _read(send, indices, identity)
            result.append(dict(track_index=track, **_summary(_selection(notes, pitches, start, end))))
        if len(result) > 1:
            columns = "track_index,notes,median_beats,under_half_beat,gaps,overlaps,velocity"
            return compact(clip_index=clip_index, columns=columns,
                           tracks=[[r.get(k) for k in columns.split(",")] for r in result])
        return compact(clip_index=clip_index, tracks=result)

    @mcp.tool()
    async def humanize_performance(track_index: StrictInt | None = None, clip_index: StrictInt | None = None,
                                   style: Literal["guitar", "bass", "keys", "lead", "drums"] | None = None,
                                   amount: StrictFloat | None = None, seed: StrictInt | None = None,
                                   pitches: list[StrictInt] | None = None, start: StrictFloat | None = None,
                                   end: StrictFloat | None = None, commit: str | None = None):
        """Preview seeded timing, touch and sustain on a zero-start Session MIDI clip.
        Optional pitches and onsets [start,end). Amount 0–1. Submit commit alone to edit this clip."""
        a, expected = await take("humanize", commit, track_index=track_index, clip_index=clip_index,
                                 style=style, amount=amount, seed=seed, pitches=pitches, start=start, end=end)
        idx = _indices(a["track_index"], a["clip_index"])
        amount = .5 if a["amount"] is None else a["amount"]
        _require(0 <= amount <= 1, "Use amount 0–1")
        sid = await _host(send)
        identity = await _identity(send, idx, sid)
        _require(identity["clip"], "Select an existing Session MIDI clip")
        length = identity["clip"]["length"]
        addr, notes = await _read(send, idx, identity, length)
        selected = _selection(notes, a["pitches"], a["start"], a["end"])
        style = a["style"] or "keys"
        edits, after = _humanize(notes, selected, style, amount, a["seed"] or 0, length, a["start"], a["end"])
        state = [sid, addr]
        if expected is None:
            token = _preview(previews, "humanize", a, state) if edits else {}
            return compact(**idx, style=style, changed=len(edits), before=_summary(selected),
                           after=_summary(after), **token)
        previews.check(expected, state)
        try:
            r = await send("modify_notes", **addr, notes=edits, set_id=sid, require_stopped=True)
            _require(r.get("verified") and r["modified_count"] == len(edits) and r["clip_id"] == addr["clip_id"],
                     "Edit not verified")
        except Exception as error:
            # The host rejects transport_running before opening the undo step.
            # There is only one mutation in this tool, so the outcome is known.
            failure = getattr(error.__cause__, "error", None)
            if isinstance(failure, dict) and failure.get("code") == "transport_running":
                raise ToolError("Playback or recording started. No notes changed. Stop and preview again.") from error
            raise _partial(compact, f"Track {idx['track_index']}, slot {idx['clip_index']}", [], [], error) from error
        return compact(**idx, modified=len(edits), verified=True)
