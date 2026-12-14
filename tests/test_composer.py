"""Compact MCP music tools through real Remote Script dispatch, with fake Live 9 objects."""
import asyncio
import json
from types import SimpleNamespace

import pytest
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError

from MCP_Server import composer, live9
from tests.test_live9_notes import LegacyClip
from tests.test_remote_script_bridge import _load_script_module, make_instance


class Clip(LegacyClip):
    is_playing = is_recording = False
    loop_start = 0.

    def __init__(self, length=4.):
        self.length = self.loop_end = length
        self.rows = []

    def get_notes(self, start, low, span, pitches):
        return tuple(n for n in self.rows if start <= n[1] < start + span)


class Slot:
    clip = None

    @property
    def has_clip(self):
        return self.clip is not None

    def create_clip(self, length):
        assert not self.has_clip
        self.clip = Clip(length)


@pytest.fixture
def host(monkeypatch, tmp_path):
    safety = tmp_path / "safety.json"
    safety.write_text("{}")
    monkeypatch.setenv("ABLETON_MCP_SAFETY_CONFIG", str(safety))
    inst = make_instance(_load_script_module())
    slot = Slot()
    mixer = SimpleNamespace(volume=SimpleNamespace(value=.7), panning=SimpleNamespace(value=0.))
    track = SimpleNamespace(name="Jazz", clip_slots=[slot], has_audio_input=False, has_midi_input=True,
                            mixer_device=mixer, mute=False, solo=False, devices=[])
    inst._song = SimpleNamespace(tracks=[track])
    calls = []

    async def send(command, **params):
        calls.append((command, params))
        reply = inst._execute_command({"type": command, "params": params})
        if reply["status"] == "error":
            raise ToolError(reply["message"])
        return reply["result"]

    mcp = FastMCP()
    composer.register(mcp, send, live9.compact)

    def call(tool="compose_pattern", **params):
        result = asyncio.run(mcp.call_tool(tool, dict(track_index=0, clip_index=0, **params)))
        assert len(result) == 1
        return json.loads(result[0].text)

    return SimpleNamespace(call=call, calls=calls, track=track, slot=slot, inst=inst)


def test_same_length_clip_replaced_immediately_after_creation_is_never_written(host, monkeypatch):
    args = dict(chords=[[60, 64]])
    preview = host.call(**args)
    create = host.inst._create_clip

    def replace(*params):
        result = create(*params)
        host.slot.clip = Clip(result["length"])
        return result

    monkeypatch.setattr(host.inst, "_create_clip", replace)
    with pytest.raises(ToolError, match="Target identity changed"):
        host.call(**args, commit=preview["commit"])
    assert not host.slot.clip.rows
    assert all(c != "add_notes_to_clip" for c, _ in host.calls)


@pytest.mark.parametrize(("attr", "value", "error"), [
    ("is_recording", True, "recording"), ("is_overdubbing", True, "overdubbing"),
    ("is_midi_clip", False, "MIDI"), ("start_marker", .5, "zero-start"),
    ("loop_start", 1., "zero-start"), ("loop_end", 2., "loop changed"),
    ("length", 2., "length"),
])
def test_recheck_destination_on_live_callback_after_final_note_read(host, monkeypatch, attr, value, error):
    clip = host.slot.clip = Clip()
    args = dict(chords=[[60, 64]])
    preview = host.call(**args)
    write = host.inst._add_notes_to_clip

    def change_between_commands(*params):
        setattr(clip, attr, value)
        return write(*params)

    monkeypatch.setattr(host.inst, "_add_notes_to_clip", change_between_commands)
    with pytest.raises(ToolError, match=error):
        host.call(**args, commit=preview["commit"])
    assert not clip.rows and not clip.selected


def test_timing_transform_rechecks_start_marker_in_commit_callback(host, monkeypatch):
    clip = host.slot.clip = Clip()
    clip.rows = [(60, .5, .25, 99, False)]
    args = dict(ops={"offset": .125})
    preview = host.call("transform_clip", **args)
    write = host.inst._cmd_modify_notes

    def move_marker(params):
        clip.start_marker = 1.
        return write(params)

    monkeypatch.setattr(host.inst, "_cmd_modify_notes", move_marker)
    with pytest.raises(ToolError, match="zero-start"):
        host.call("transform_clip", **args, commit=preview["commit"])
    assert clip.rows == [(60, .5, .25, 99, False)] and not clip.replacements


def test_odd_meter_drums_preview_commit_readback(host):
    args = dict(beats=3.5, lanes={"36": "X...x..", "42": "xg"}, swing=60)
    preview = host.call(**args)
    assert [name for name, _ in host.calls] == ["get_target_identity"]
    assert preview["preview"] == 18 and len(preview["first"]) == 8
    assert preview["first"][0] == [36, 0., .24, 120, False]
    assert preview["first"][2][0:2] == [42, .3] and preview["first"][2][3] == 43
    assert not host.slot.has_clip and all(c.startswith("get_") for c, _ in host.calls)
    result = host.call(**args, commit=preview["commit"])
    assert result == dict(track_index=0, clip_index=0, added=18, verified=True)
    assert host.slot.clip.length == 3.5
    writes = [(c, p) for c, p in host.calls if not c.startswith("get_")]
    assert [c for c, p in writes] == ["create_clip", "add_notes_to_clip"]
    assert writes[0][1]["slot_id"] and writes[0][1]["target_id"] == writes[1][1]["target_id"]
    assert writes[1][1]["clip_id"] and writes[1][1]["revision"]
    assert host.calls[-1][0] == "get_notes"
    with pytest.raises(ToolError, match="Clip has notes"):
        host.call(**args, commit=preview["commit"])


def test_voiced_chords_and_arpeggios(host):
    host.slot.clip = Clip()
    chords = [[67, 60, 64], [], [57, 67, 72], [55, 62, 70]]
    voiced = host.call(chords=chords, gate=1)
    assert voiced["preview"] == 9 and voiced["first"][3] == [57, 2., 1., 96, False]
    args = dict(chords=chords, arp="updown", step=.25)
    arp = host.call(**args)
    assert [row[0] for row in arp["first"]] == [60, 64, 67, 64, 57, 67, 72, 67]
    host.call(**args, commit=arp["commit"])
    assert len(host.slot.clip.rows) == 12
    assert all(c != "create_clip" for c, _ in host.calls)


def test_strummed_block_chords_descend_and_preserve_triplet_precision(host):
    down = host.call(chords=[[60, 67, 64]], strum=-1/3, gate=1)
    assert down["first"] == [[67, 0., 4., 96, False], [64, 1/3, 4-1/3, 96, False],
                             [60, 2/3, 4-2/3, 96, False]]
    triplets = host.call(lanes={"42": "Xgg"}, step=1/3)
    assert triplets["preview"] == 12 and triplets["first"][1][1] == 1/3


def test_seeded_random_arp_humanizes_reproducibly_and_binds_preview(host):
    args = dict(chords=[[60, 63, 67, 70]], arp="random", timing_std=.02, velocity_std=4)
    preview = host.call(seed=20, **args)
    assert preview == host.call(seed=20, **args)
    assert preview["first"] != host.call(seed=21, **args)["first"]
    with pytest.raises(ToolError, match="Preview"):
        host.call(seed=21, commit=preview["commit"], **args)
    assert not host.slot.has_clip
    host.track.clip_slots[0] = Slot()
    with pytest.raises(ToolError, match="Preview"):
        host.call(seed=20, commit=preview["commit"], **args)
    assert all(c.startswith("get_") for c, _ in host.calls)


@pytest.mark.parametrize("bad", [
    {"lanes": {"128": "X"}}, {"lanes": {"36": "xx?"}}, {"lanes": {"36": "."}},
    {"chords": [[True]]}, {"chords": [[60, 60]]}, {"chords": [[128]]},
    {"chords": [[60]], "lanes": {"60": "x"}}, {"lanes": {"36": "x"}, "gate": 0},
    {"lanes": {"36": "x"}, "step": .3}, {"lanes": {"36": "x"}, "swing": float("nan")},
    {"lanes": {"36": "x"}, "beats": 65536}, {"chords": [[60], [61], [62]], "arp": "up"},
    {"chords": [[60, 62, 64]], "strum": 2.}, {"chords": [[60]], "strum": .1, "arp": "down"},
])
def test_invalid_patterns_fail_before_contacting_live(host, bad):
    with pytest.raises(ToolError):
        host.call(**bad)
    assert not host.calls


def test_refuses_audio_and_recording_slots(host):
    host.track.has_midi_input = False
    with pytest.raises(ToolError, match="MIDI track"):
        host.call(lanes={"36": "x"})
    host.track.has_midi_input = True
    host.slot.clip = Clip()
    host.slot.clip.is_recording = True
    with pytest.raises(ToolError, match="recording"):
        host.call(lanes={"36": "x"})


def test_failed_readback_is_never_retried(host):
    clip = host.slot.clip = Clip()
    clip.set_notes = lambda notes: clip.rows.extend(notes[:1])
    preview = host.call(lanes={"36": "x..."})
    with pytest.raises(ToolError, match="readback mismatch"):
        host.call(lanes={"36": "x..."}, commit=preview["commit"])
    assert len(clip.rows) == 1
    assert [c for c, _ in host.calls].count("add_notes_to_clip") == 1


def test_guarded_write_detects_notes_hidden_outside_an_apparently_empty_loop(host):
    clip = host.slot.clip = Clip()
    clip.rows = [(60, 8., .25, 99, False)]
    preview = host.call(chords=[[60, 64]])
    assert not clip.selected
    with pytest.raises(ToolError, match="Hidden notes"):
        host.call(chords=[[60, 64]], commit=preview["commit"])
    assert not clip.selected and clip.rows == [(60, 8., .25, 99, False)]


def test_transform_targets_only_changed_unmuted_notes_and_preserves_precision(host):
    clip = host.slot.clip = Clip()
    clip.rows = [(60, 1/3, 1/6, 99, False), (60, 2/3, .25, 90, True), (67, 2., .5, 80, False)]
    args = dict(ops={"velocity": {"add": 6}}, pitches=[60])
    preview = host.call("transform_clip", **args)
    assert preview["first"] == [[60, 1/3, 1/6, 105, False]] and not clip.selected
    result = host.call("transform_clip", **args, commit=preview["commit"])
    assert result["modified"] == 1 and result["verified"]
    assert clip.rows == [(60, 1/3, 1/6, 105, False), (60, 2/3, .25, 90, True), (67, 2., .5, 80, False)]
    command, params = host.calls[-1]
    assert command == "modify_notes" and params["revision"] and params["clip_id"] and params["target_id"]
    assert params["notes"] == [dict(note_id=0, velocity=105)]


def test_transform_detects_changed_revision_and_protects_hidden_notes(host):
    clip = host.slot.clip = Clip()
    clip.rows = [(60, .2, .125, 99, False)]
    ops = {"quantize": {"grid": .25}, "swing": {"percent": 60}}
    preview = host.call("transform_clip", ops=ops)
    assert preview["first"] == [[60, .3, .125, 99, False]]
    clip.rows.append((67, 2., .25, 72, False))
    with pytest.raises(ToolError, match="Preview"):
        host.call("transform_clip", ops=ops, commit=preview["commit"])
    assert all(c.startswith("get_") for c, _ in host.calls)
    clip.rows.append((65, 9., .25, 99, False))
    preview = host.call("transform_clip", ops=ops)
    with pytest.raises(ToolError, match="outside"):
        host.call("transform_clip", ops=ops, commit=preview["commit"])
    assert not clip.replacements and len(clip.rows) == 3


def test_range_selection_and_nonzero_loop_protection(host):
    clip = host.slot.clip = Clip()
    clip.loop_start, clip.loop_end = 4., 8.
    clip.rows = [(60, 4 + 1/3, .25, 96, False), (61, 6., .25, 96, False)]
    args = dict(ops={"transpose": 3}, start=4., end=6.)
    preview = host.call("transform_clip", **args)
    assert preview["first"] == [[63, 4 + 1/3, .25, 96, False]]
    host.call("transform_clip", **args, commit=preview["commit"])
    assert clip.rows == [(63, 4 + 1/3, .25, 96, False), (61, 6., .25, 96, False)]
    with pytest.raises(ToolError, match="zero-start"):
        host.call("transform_clip", ops={"offset": .05})
    with pytest.raises(ToolError, match="start before end"):
        host.call("transform_clip", ops={"transpose": 3}, start=6., end=4.)


def test_transform_reads_all_pages_and_sends_only_changes(host):
    clip = host.slot.clip = Clip(516)
    clip.rows = [(60, float(i), .25, 99, False) for i in range(512)] + [(72, 515., .25, 99, False)]
    args = dict(ops={"transpose": -5}, pitches=[72])
    preview = host.call("transform_clip", **args)
    assert preview["preview"] == 1
    assert [p["offset"] for c, p in host.calls if c == "get_notes"] == [0, 512]
    host.call("transform_clip", **args, commit=preview["commit"])
    assert clip.rows[-1][0] == 67
    assert host.calls[-1][1]["notes"] == [dict(note_id=512, pitch=67)]


def test_transform_rejects_unsafe_pitches_overlap_and_unknown_fields(host):
    clip = host.slot.clip = Clip()
    clip.rows = [(60, 0., .5, 99, False), (61, .25, .5, 99, False)]
    for ops in ({"transpose": 1}, {"transpose": 120}, {"quantize": {"grdi": .25}}):
        with pytest.raises(ToolError):
            host.call("transform_clip", ops=ops, pitches=[60])
    assert not clip.replacements
