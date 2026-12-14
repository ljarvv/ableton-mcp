"""Regression checks for stale targets, readback and checkpoint completeness."""
from types import SimpleNamespace as NS

import pytest

from tests.test_composer import Clip, Slot
from tests.test_integrated_mixer import Param
from tests.test_live9_browser import host as browser_host
from tests.test_remote_script_bridge import _load_script_module, make_instance, meter_song, meter_track
from tests.test_sound_tools import Envelope


@pytest.fixture
def surface(tmp_path, monkeypatch):
    safety = tmp_path / "safety.json"
    safety.write_text("{}")
    monkeypatch.setenv("ABLETON_MCP_SAFETY_CONFIG", str(safety))
    rs = _load_script_module()
    inst = make_instance(rs)
    track = meter_track()
    slot = Slot()
    track.clip_slots = [slot]
    track.duplicate_clip_to_arrangement = lambda *args: pytest.fail("Unexpected copy")
    inst._song = meter_song(track)
    inst._song.return_tracks = []
    inst._song.master_track = meter_track()
    def call(command, **params):
        return inst._execute_command(dict(type=command, params=params))
    set_id = call("get_script_info")["result"]["set_id"]
    return NS(rs=rs, inst=inst, track=track, slot=slot, call=call, set_id=set_id)


def test_set_guard_rejects_old_keys_even_for_unaddressed_operations(surface):
    s = surface
    s.inst._song = meter_song(meter_track())
    s.inst._song.tempo = 115
    assert s.call("set_tempo", set_id=s.set_id, tempo=144)["error"]["code"] == "stale_set"
    assert s.inst._song.tempo == 115
    current = s.call("get_script_info")["result"]["set_id"]
    assert current != s.set_id
    assert s.call("edit_structure", set_id=current, action="create_track",
                  expected_track_count=2)["error"]["code"] == "stale_target"


@pytest.mark.parametrize("command", ["set_clip_name", "fire_clip", "stop_clip",
                                     "duplicate_session_clip_to_arrangement", "add_notes_to_clip"])
def test_replacement_rejected_by_clip_identity_alone(surface, command):
    s = surface
    s.slot.create_clip(4)
    target = s.call("get_target_identity", track_index=0, clip_index=0, with_clip_info=True)["result"]
    assert target["is_midi_track"] and target["clip"]["is_midi_clip"] and target["clip"]["length"] == 4
    s.slot.clip = Clip(4)
    reply = s.call(command, track_index=0, clip_index=0, clip_id=target["clip"]["target_id"], name="New")
    assert reply["error"]["code"] == "stale_target"
    assert s.slot.clip.name == "Piano" and not s.slot.clip.rows


def test_read_revision_roundtrip_and_partial_append(surface):
    s = surface
    empty = s.call("create_clip", read_revision=True)["result"]
    assert empty["count"] == 0 and empty["length"] == 4
    args = dict(notes=[{"pitch": 60}], revision=empty["revision"], clip_id=empty["target_id"])
    write = s.call("add_notes_to_clip", **args)["result"]
    assert write["verified"] and write["note_count"] == 1
    assert s.call("add_notes_to_clip", **args)["error"]["code"] == "stale_target"
    assert s.call("duplicate_session_clip_to_arrangement",
                  revision=empty["revision"])["error"]["code"] == "stale_target"
    # The host silently ignoring a write must not be reported as success.
    s.slot.clip.set_notes = lambda rows: None
    args.update(revision=write["revision"], notes=[{"pitch": 61}])
    assert s.call("add_notes_to_clip", **args)["error"]["code"] == "append_unverified"
    assert len(s.slot.clip.rows) == 1


def test_guard_slot_and_track_separately(surface):
    s = surface
    assert s.call("create_clip", slot_id="old")["error"]["code"] == "stale_target"
    assert s.call("create_clip", target_id="old")["error"]["code"] == "stale_target"
    assert s.call("set_track_name", name="New", target_id="old")["error"]["code"] == "stale_target"
    assert not s.slot.has_clip and s.track.name == "Instrument"


@pytest.mark.parametrize("attr", ["is_playing", "record_mode", "session_record"])
def test_bulk_edit_checks_transport_on_edit_tick(surface, attr):
    s = surface
    key = s.call("get_target_identity", clip_index=0, with_clip_info=True)["result"]
    assert key["is_frozen"] is False
    args = dict(target_id=key["target_id"], slot_id=key["slot_id"], set_id=s.set_id, require_stopped=True)
    setattr(s.inst._song, attr, True)
    assert s.call("create_clip", **args)["error"]["code"] == "transport_running"
    assert not s.slot.has_clip
    setattr(s.inst._song, attr, False)
    assert s.call("create_clip", **args)["status"] == "success"


def test_guard_arrangement_copy_against_marker_edit(surface):
    surface.slot.create_clip(4)
    assert surface.call("duplicate_session_clip_to_arrangement", expected_beats=[0, 1])["error"]["code"] == "stale_target"


def test_loader_binds_uri_track_and_existing_chain(surface):
    effect = NS(name="Utility", is_loadable=True, is_device=True, uri="device:fx")
    inst, browser = browser_host(surface.rs, audio_effects=NS(children=[effect]))
    track = inst._song.tracks[0]
    target = inst._identity_for(track)
    path = "audio_effects/Utility"
    for fields in (dict(expected_uri="old"), dict(target_id="old"), dict(expected_device_count=1)):
        with pytest.raises(surface.rs.CommandFailure):
            inst._load_browser_item(0, path, fields)
        assert not track.devices
    op = inst._load_browser_item(0, path, dict(target_id=target, expected_uri=effect.uri, expected_device_ids=[]))
    result = op.poll()
    op.close()
    assert result["device_ids"] == [inst._identity_for(track.devices[0])]
    track.devices = [NS(name="Other")]
    with pytest.raises(surface.rs.CommandFailure):
        inst._load_browser_item(0, path, dict(expected_device_ids=result["device_ids"]))


def test_automation_rechecks_samples_and_range_before_insert(surface):
    s = surface
    s.slot.create_clip(4)
    env = Envelope()
    s.slot.clip.automation_envelope = lambda param: env
    s.track.mixer_device.volume = NS(name="Vol", value=.5, min=0., max=1.)
    args = dict(device_path=[], parameter_index=0, clip_index=0, track_index=0)
    read = s.call("get_clip_automation", **args)["result"]
    assert "enabled" not in read
    s.track.mixer_device.volume.is_enabled = False
    assert s.call("get_clip_automation", with_status=True, **args)["result"]["enabled"] is False
    s.track.mixer_device.volume.is_enabled = True
    args.update(zip(("target_id", "device_id", "clip_id", "parameter_id"), read["edit_key"]))
    args.update(steps=[[0, 1, .5]], overwrite=True)
    for changes in (dict(expected_samples=[[0, .5]]), dict(expected_beats=[0, 2]), dict(slot_id="old")):
        assert s.call("write_clip_automation", **dict(args, **changes))["error"]["code"] == "stale_target"
    assert not env.steps


@pytest.fixture
def console(surface):
    s = surface
    s.track.mixer_device = NS(volume=Param(.65), panning=Param(.2, -1, 1), sends=[Param(.25), Param(.3)])
    s.inst._song.return_tracks = [NS(name="Echo", identity=object()), NS(name="Echo", identity=object())]
    s.mix = s.call("get_mixer_state", with_return_ids=True)["result"]
    s.before = dict(volume=.65, panning=.2, mute=False, solo=False, sends={"0": .25, "1": .3})
    s.args = dict(target_id=s.mix["target_id"], volume_db=-6, panning=-.1, mute=True, solo=True,
                  sends={"0": .6, "1": .7}, expected_mixer=s.before,
                  expected_return_ids={str(i): row["return_id"] for i, row in enumerate(s.mix["sends"])})
    return s


@pytest.mark.parametrize("field", ["volume", "panning", "mute", "solo", "send", "returns"])
def test_guarded_mix_rejects_stale_target_before_first_write(console, field):
    s = console
    if field == "returns":
        s.inst._song.return_tracks.reverse()
    elif field == "send":
        s.track.mixer_device.sends[1].value += 1e-8
    elif field in ("mute", "solo"):
        setattr(s.track, field, True)
    else:
        getattr(s.track.mixer_device, field).value += 1e-8
    read = s.call("get_mixer_state")["result"]
    assert "return_id" not in read["sends"][0]
    failure = s.call("set_track_mixer", **s.args)
    assert failure["error"]["code"] == "stale_target"
    assert ("Return tracks changed" if field == "returns" else "Mixer changed") in failure["message"]
    assert read == s.call("get_mixer_state")["result"]


def test_guarded_mixer_requires_complete_shape_and_converts_db(console):
    s = console
    for bad in (dict(expected_mixer=None), dict(expected_mixer={}), dict(expected_return_ids={}),
                dict(expected_mixer=dict(s.before, sends={})), dict(expected_mixer=dict(s.before, mute=0))):
        assert s.call("set_track_mixer", **dict(s.args, **bad))["status"] == "error"
    assert s.mix == s.call("get_mixer_state", with_return_ids=True)["result"]
    op = s.call("set_track_mixer", **s.args)
    result = op.poll()
    op.close()
    assert result["mute"] and result["solo"] and result["volume"]["value"] == pytest.approx(54 / 66)
    assert [p["value"] for p in result["sends"]] == [.6, .7]


def test_send_envelope_checks_destination_even_if_send_parameter_is_unchanged(console):
    s = console
    s.slot.create_clip(4)
    env = Envelope()
    s.slot.clip.automation_envelope = lambda param: env
    s.track.mixer_device.sends[1].name = "B"
    args = dict(track_index=0, clip_index=0, device_path=[], parameter_index=3)
    read = s.call("get_clip_automation", with_status=True, **args)["result"]
    assert read["return_id"] == s.mix["sends"][1]["return_id"]
    args.update(zip(("target_id", "device_id", "clip_id", "parameter_id"), read["edit_key"]))
    args.update(steps=[[0, 1, .5]], overwrite=True, expected_return_id=read["return_id"])
    s.inst._song.return_tracks.reverse()
    assert s.call("write_clip_automation", **args)["error"]["code"] == "stale_target"
    assert not env.steps
    s.inst._song.return_tracks.reverse()
    op = s.call("write_clip_automation", **args)
    assert op.poll()["verified_midpoints"] == 1
    op.close()


def test_patch_and_single_control_reject_stale_raw_values(surface):
    s = surface
    info = s.call("get_script_info")["result"]
    assert info["guarded_controls"] and "guarded_controls" not in info["host_features"]
    gain, mix = Param(.5), Param(.3)
    gain.name, mix.name = "Gain", "Mix"
    device = NS(name="Filter", parameters=[gain, mix])
    s.track.devices = [device]
    target = dict(target_id=s.inst._identity_for(s.track), device_id=s.inst._identity_for(device))
    patch = dict(target, changes=[[1, "Mix", .7], [0, "Gain", .9]])
    for invalid in (None, [], [.3], [.3, False], [.3, .5000001], [.5, .3]):
        failure = s.call("set_device_patch", **patch, expected_values=invalid)
        assert failure["status"] == "error" and mix.value == .3 and gain.value == .5
    op = s.call("set_device_patch", **patch, expected_values=[.3, .5])
    assert op.poll()["verified"] == 2
    op.close()
    args = dict(target, parameter_index=1, parameter_id=s.inst._identity_for(mix), value=.4)
    assert s.call("set_device_parameter_value", **args, expected_value=.3)["error"]["code"] == "stale_target"
    assert mix.value == .7
    op = s.call("set_device_parameter_value", **args, expected_value=.7)
    assert op.poll()["value"] == .4
    op.close()


def checkpoint(s):
    op = s.call("get_session_snapshot", strict=True, set_id=s.set_id)
    try:
        while True:
            result = op.poll()
            if result is not s.rs._WAIT_FOR_TICK:
                return result
    finally:
        op.close()


def test_failed_note_read_never_looks_empty_in_strict_checkpoint(surface):
    s = surface
    s.slot.create_clip(4)
    assert checkpoint(s)["strict"]
    def fail(*args):
        raise RuntimeError("host read failed")
    s.slot.clip.get_notes = fail
    with pytest.raises(s.rs.CommandFailure, match="Cannot read track 0 clip 0"):
        checkpoint(s)


def test_strict_checkpoint_counts_omissions_and_bounds_examples(surface):
    s = surface
    s.track.devices = [NS(name="Flanger", class_name="PluginDevice", parameters=[object()] * 19)]
    result = checkpoint(s)
    assert result["omission_count"] == 19 and len(result["omissions"]) == 8
    assert "Flanger" in result["omissions"][0]


@pytest.mark.parametrize("change", ["playback", "replace", "edit"])
def test_checkpoint_yields_and_detects_changes_across_ticks(surface, change):
    s = surface
    s.slot.create_clip(4)
    s.track.clip_slots.extend(Slot() for _ in range(72))
    op = s.call("get_session_snapshot", strict=True)
    assert op.poll() is s.rs._WAIT_FOR_TICK
    if change == "playback":
        s.inst._song.is_playing = True
    elif change == "replace":
        s.slot.clip = Clip(4)
    else:
        assert s.call("set_track_name", name="Other")["status"] == "success"
    with pytest.raises(ValueError, match="changed|playback"):
        while op.poll() is s.rs._WAIT_FOR_TICK:
            pass
    op.close()
