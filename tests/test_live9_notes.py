"""Live 9's five-field MIDI tuple API, without modern Live note methods."""
from types import SimpleNamespace

import pytest

from tests.test_remote_script_bridge import _load_script_module, make_instance


class LegacyClip:
    name = "Piano"
    is_midi_clip = True
    length = 4.0
    loop_start = 4.0
    loop_end = 8.0
    selected = False
    replacements = 0

    def __init__(self):
        self.rows = [(60, 4.5, .25, 98, False), (62, 7.5, .5, 80, True)]

    def get_notes(self, start, low, span, pitches):
        assert (start, low, span, pitches) == (0., 0, 8., 128)
        return tuple(n for n in self.rows if start <= n[1] < start + span)

    def set_notes(self, rows):
        assert isinstance(rows, tuple)
        assert all(type(n[3]) is int for n in rows)
        self.rows.extend(rows)

    def remove_notes(self, start, low, span, pitches):
        to_remove = self.get_notes(start, low, span, pitches)
        self.rows = [row for row in self.rows if row not in to_remove]

    def select_all_notes(self):
        self.selected = True

    def get_selected_notes(self):
        assert self.selected
        return tuple(reversed(self.rows))

    def replace_selected_notes(self, rows):
        assert self.selected and isinstance(rows, tuple)
        self.replacements += 1
        self.rows = list(rows)
        self.selected = False

    def deselect_all_notes(self):
        self.selected = False


@pytest.fixture
def setup():
    rs = _load_script_module()
    host, clip = make_instance(rs), LegacyClip()
    slot = SimpleNamespace(clip=clip, has_clip=True)
    host._song = SimpleNamespace(tracks=[SimpleNamespace(name="Keys", clip_slots=[slot])])
    params = dict(track_index=0, location="session", clip_index=0)
    read = host._cmd_get_notes(params)
    params.update(target_id=read["track_id"], clip_id=read["target_id"], revision=read["revision"])
    return host, clip, params


def test_legacy_add_read_clear_preserves_beat_precision_and_integer_velocity(setup):
    host, clip, _ = setup
    result = host._add_notes_to_clip(0, 0, [
        dict(pitch=72, start_time=5 + 1/3, duration=1/6, velocity=77, probability=.3),
        dict(pitch=77, start_time=6., mute=True),
    ])
    assert result["note_count"] == 2 and result["api_used"] == "set_notes"
    assert result["ignored_fields"] == ["probability"]
    read = host._get_clip_notes(0, 0)
    assert read["note_count"] == 4
    assert read["notes"][2] == dict(pitch=72, start_time=5 + 1/3, duration=1/6, velocity=77, mute=False)
    assert host._clear_notes_from_clip(0, 0)["cleared_count"] == 4
    assert clip.rows == []


def test_legacy_add_preflights_velocity_before_writing_batch(setup):
    host, clip, _ = setup
    with pytest.raises(ValueError, match="whole-number"):
        host._add_notes_to_clip(0, 0, [dict(pitch=33), dict(pitch=45, velocity=51.2)])
    assert len(clip.rows) == 2


def test_legacy_read_does_not_misrepresent_failure_as_empty_or_allow_clear(setup):
    host, clip, _ = setup
    def broken(*args):
        raise RuntimeError("Host read failed")
    clip.get_notes = broken
    with pytest.raises(RuntimeError, match="Host read failed"):
        host._get_clip_notes(0, 0)
    with pytest.raises(RuntimeError, match="Host read failed"):
        host._clear_notes_from_clip(0, 0)
    assert len(clip.rows) == 2


def test_legacy_get_notes_pages_with_global_ids_and_edits_in_one_call(setup):
    host, clip, params = setup
    first = host._cmd_get_notes(dict(params, limit=1))
    second = host._cmd_get_notes(dict(params, offset=first["next_offset"], limit=1))
    assert first["count"] == 2 and "next_offset" not in second
    assert second["notes"][0]["note_id"] == 1
    assert first["revision"] == second["revision"] and not clip.selected
    out = host._cmd_modify_notes(dict(params, notes=[dict(note_id=1, pitch=64), dict(note_id=0, velocity=70)]))
    assert out["verified"] and out["modified_count"] == 2
    assert clip.rows == [(60, 4.5, .25, 70, False), (64, 7.5, .5, 80, True)]
    assert not clip.selected and clip.replacements == 1
    with pytest.raises(ValueError, match="stale"):
        host._cmd_modify_notes(dict(params, notes=[dict(note_id=0, velocity=70)]))


@pytest.mark.parametrize("bad_edit", [
    dict(note_id=1, probability=.25), dict(note_id=1, pitch=128),
    dict(note_id=0, velocity=88), dict(note_id=2, pitch=54),
])
def test_legacy_edit_rejects_bad_batch_before_touching_clip(setup, bad_edit):
    host, clip, params = setup
    with pytest.raises((ValueError, IndexError)):
        host._cmd_modify_notes(dict(params, notes=[dict(note_id=0, pitch=67), bad_edit]))
    assert not clip.selected and not clip.replacements


def test_legacy_edit_guards_against_hidden_notes_and_newer_expression_data(setup):
    host, clip, params = setup
    clip.rows.append((57, 12., .25, 90, False))
    cmd = dict(params, notes=[dict(note_id=0, duration=.75)])
    with pytest.raises(ValueError, match="outside"):
        host._cmd_modify_notes(cmd)
    clip.get_notes_extended = lambda *a: ()
    with pytest.raises(ValueError, match="unsupported"):
        host._cmd_modify_notes(cmd)
    assert not clip.selected and not clip.replacements


def test_legacy_edit_restores_and_verifies_after_partial_host_write(setup):
    host, clip, params = setup
    original = clip.rows[:]
    replace = clip.replace_selected_notes
    def incomplete(rows):
        replace(rows if clip.replacements else rows[:1])
    clip.replace_selected_notes = incomplete
    with pytest.raises(ValueError, match="restored") as exc:
        host._cmd_modify_notes(dict(params, notes=[dict(note_id=0, pitch=72)]))
    assert exc.value.details["rollback_complete"] is True
    assert clip.rows == original and not clip.selected
