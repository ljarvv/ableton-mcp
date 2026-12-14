"""The compact server sends only targeted reads for production checks."""
from unittest.mock import Mock

import pytest

from MCP_Server import live9
from tests.test_compact_tools import call, host
from tests.test_live9_notes import LegacyClip


def test_append_refuses_changed_clip_and_unverified_write(host):
    loc = dict(track_index=0, clip_index=0)
    key = call("get_notes", **loc, limit=1)["edit_key"]
    replacement = LegacyClip()
    host.track.clip_slots[0].clip = replacement
    op = dict(**loc, notes=[[72, 5, .5, 74]], error=True)
    assert "stale_target" in call("add_notes_to_clip", **op, edit_key=key)
    assert len(replacement.rows) == 2
    key = call("get_notes", **loc, limit=1)["edit_key"]
    replacement.set_notes = Mock()
    assert "append_unverified" in call("add_notes_to_clip", **op, edit_key=key)
    replacement.set_notes.assert_called_once()
    assert len(replacement.rows) == 2


@pytest.mark.parametrize("reply", [{"modified_count": 1, "clip_id": "c"},
                                    {"verified": True, "modified_count": 1, "clip_id": "other"},
                                    {"verified": True, "modified_count": 0, "clip_id": "c"}])
def test_explicit_note_change_needs_verified_count_and_clip(monkeypatch, reply):
    exchange = Mock(return_value=reply)
    monkeypatch.setattr(live9, "_exchange", exchange)
    result = call("modify_notes", track_index=0, clip_index=0, edit_key=["t", "c", "r"],
                  notes=[{"note_id": 1, "velocity": 72}], error=True)
    assert "unverified" in result and exchange.call_count == 1


def test_targeted_check_counts_without_copying_notes_or_moving_transport(monkeypatch):
    seen = []
    def read(cmd, p):
        seen.append(cmd)
        assert cmd.startswith("get_")
        if cmd == "get_session_info":
            return dict(current_song_time=1., is_playing=False)
        if cmd == "get_track_info":
            assert p["limit"] == 1 and p["offset"] == 3
            return dict(name="Lead", target_id="original", is_midi_track=True,
                        clip_slots=[dict(index=3, has_clip=True, clip={"name": "Bar"})],
                        devices=[dict(name="Analog")], mute=True, arm=False)
        assert p["target_id"] == "original"
        if cmd == "get_notes":
            assert p["limit"] == 1
            return dict(count=4, target_id="clip")
        if cmd == "get_track_routing":
            return dict(input_type="No Input", output_type="Master", output_channel="")
        if cmd == "get_clip_automation":
            assert p["clip_id"] == "clip"
            return dict(samples=[[.5, .25], [1.5, .75]], edit_key=["original", "device", "clip", "param"])
        raise AssertionError(cmd)
    monkeypatch.setattr(live9, "_exchange", read)
    args = dict(track_indices=[0], clip_index=3, routing=True, expected_notes={"0": 4},
                envelopes=[[0, [0], 1, [[.5, .25], [1.5, .75]]]])
    report = call("verify_production", **args)
    assert report["issues"] == [] and report["envelope_samples"] == 2
    assert report["tracks"][0][5] == ["mute"]
    assert report["transport"] == "stopped"
    assert "get_session_snapshot" not in seen
    args.update(expected_notes={"0": 5}, envelopes=[[0, [0], 1, [[.5, .5], [1.5, .75]]]])
    assert len(call("verify_production", **args)["issues"]) == 2


def test_empty_slot_skips_automation_report(monkeypatch):
    response = dict(current_song_time=0., is_playing=False)
    sender = Mock(side_effect=[response, dict(name="Keys", target_id="original",
                                              clip_slots=[], devices=[]), response])
    monkeypatch.setattr(live9, "_exchange", sender)
    result = call("verify_production", track_indices=[0], clip_index=0,
                  envelopes=[[0, [], 0, [[.5, .25]]]])
    assert "skipped envelope" in result["issues"][1][-1]
    assert sender.call_count == 3


@pytest.mark.parametrize("playing,beat,state", [
    (True, 0., "stationary"), (True, .45, "moving"), (False, 0., "changed"),
])
def test_start_probes_the_audio_clock_without_repeating_play(monkeypatch, playing, beat, state):
    exchange = Mock(side_effect=[{"is_playing": True},
                                 dict(is_playing=True, current_song_time=0.),
                                 dict(is_playing=playing, current_song_time=beat)])
    monkeypatch.setattr(live9, "_exchange", exchange)
    result = call("playback", action="start")
    assert result["is_playing"] is playing and result["transport"] == state
    assert ("Audio Preferences" in result.get("warning", "")) == (state == "stationary")
    assert [c.args[0] for c in exchange.call_args_list] == [
        "start_playback", "get_session_info", "get_session_info"]


def test_first_inspection_read_reconnects_once_but_edit_preflight_never_retries(monkeypatch):
    connection = live9.AbletonConnection("unused", 0)
    info = dict(script_version=live9.EXPECTED_REMOTE_SCRIPT_VERSION, protocol_version=1,
                host_features={}, set_id="set", guarded_controls=True)
    connection.send_command = Mock(side_effect=[info, ConnectionError("first"), info,
                                               dict(tracks=[], track_count=0, truncated=False),
                                               ConnectionError("reset")])
    monkeypatch.setattr(live9, "connection", connection)
    assert call("get_tracks_overview")["count"] == 0
    assert "reset" in call("create_instrument_track", name="Piano", instrument="instruments/Analog", error=True)
    assert connection.send_command.call_count == 5


def test_compact_catalog_preserves_validation():
    import asyncio
    schemas = {t.name: t.inputSchema for t in asyncio.run(live9.mcp.list_tools())}
    overview = schemas["get_tracks_overview"]["properties"]
    assert "title" not in overview["offset"] and overview["offset"]["default"] == 0
    assert "edit_key" in schemas["add_notes_to_clip"]["required"]
    assert "default" not in schemas["design_sound"]["properties"]["commit"]


def test_progress_is_bounded_and_omits_musical_content(tmp_path, monkeypatch):
    import logging
    import time
    import json
    logger = logging.Logger("test")
    monkeypatch.setattr(live9, "_progress", logger)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    live9._enable_progress()
    try:
        scope = live9._Call("design_sound", committing=True, started=time.monotonic())
        live9._record(scope, "set_device_patch", dict(name="private", track_index=3,
                                                      changes=[["private", .321]]))
        live9._record(live9._Call("find_sound"), "complete")
        data = (tmp_path / "AbletonMCP" / "production.jsonl").read_text()
        assert "private" not in data and "changes" not in data
        assert json.loads(data)["track_index"] == 3
        assert logger.handlers[0].maxBytes == 262144 and logger.handlers[0].backupCount == 1
    finally:
        logger.handlers[0].close()


def test_production_commit_cannot_interleave_with_another_edit(host):
    with live9._edit_lock:
        assert "No edit sent" in call("design_sound", commit="unused", error=True)
        assert "No edit sent" in call("create_track", name="Skipped", error=True)
        assert not host.calls
        assert call("get_notes", track_index=0, clip_index=0, limit=1)["count"] == 2
    assert "expired" in call("design_sound", commit="unused", error=True)
    assert not live9._edit_lock.locked()


@pytest.mark.parametrize("bad", [dict(track_indices=[]), dict(track_indices=[0, 0]),
                                  dict(track_indices=[0], expected_notes={"0": 1}),
                                  dict(track_indices=[0], clip_index=1, envelopes=[[1, [], 1, [[.5, 0]]]])])
def test_verify_rejects_invalid_scope_before_reading(host, bad):
    assert call("verify_production", **bad, error=True)
    assert host.calls == []


def test_brief_parameter_and_tracks_flags(host):
    host.track.has_audio_input = False
    host.track.has_midi_input = True
    r = call("get_tracks_overview")
    assert r["muted"] == [0] and "solo" not in r and "session_clips" in r["columns"]
    r = call("get_device_parameters", track_index=0, brief=True)
    assert r["columns"] == "index,name,display" and len(r["parameters"][0]) == 3
    assert "edit_key" not in r


def test_handshake_rejects_edit_across_set_change(monkeypatch):
    connection = live9.AbletonConnection("unused", 0)
    def info(key):
        return dict(set_id=key, script_version=live9.EXPECTED_REMOTE_SCRIPT_VERSION,
                    protocol_version=1, host_features={}, capabilities=[], guarded_controls=True)
    connection.send_command = Mock(side_effect=[info("first"), {"target_id": "track"}, info("second")])
    monkeypatch.setattr(live9, "connection", connection)
    result = call("rename", track_index=0, name="Keys", error=True)
    assert "changed" in result
    assert [r.args[0] for r in connection.send_command.call_args_list] == [
        "get_script_info", "get_target_identity", "get_script_info"]
    assert connection.send_command.call_args_list[1].args[1]["set_id"] == "first"
    assert live9._call.get() is None


def test_cached_surface_reads_but_refuses_unguarded_edits(monkeypatch):
    connection = live9.AbletonConnection("unused", 0)
    info = dict(script_version="1.10.0-live9", protocol_version=1, host_features={}, python="2.7.12")
    connection.send_command = Mock(side_effect=[info, info])
    monkeypatch.setattr(live9, "connection", connection)
    assert call("get_remote_script_info")["update_available"] == live9.EXPECTED_REMOTE_SCRIPT_VERSION
    assert "Setup-Live9" in call("create_track", name="Do not create", error=True)
    assert connection.send_command.call_count == 2


def test_incomplete_matching_host_cannot_enable_edits(monkeypatch):
    connection = live9.AbletonConnection("unused", 0)
    connection.send_command = Mock(return_value=dict(
        script_version=live9.EXPECTED_REMOTE_SCRIPT_VERSION, set_id="set",
        protocol_version=1, host_features={}))
    monkeypatch.setattr(live9, "connection", connection)
    assert "Missing Live edit guards" in call("create_track", name="Check", error=True)
    connection.send_command.assert_called_once_with("get_script_info")


@pytest.mark.parametrize("tool,command", [
    ("set_device_parameter", "set_device_parameter_value"), ("mixer", "set_track_mixer"),
])
def test_knob_move_after_read_before_callback_is_protected(host, monkeypatch, tool, command):
    exchange = live9._exchange
    param = host.track.devices[0].parameters[0] if tool == "set_device_parameter" else host.track.mixer_device.volume
    def moved(cmd, args):
        if cmd == command:
            param.value = .4
        return exchange(cmd, args)
    monkeypatch.setattr(live9, "_exchange", moved)
    args = dict(device_index=0, parameter_index=0, value=.9) if tool == "set_device_parameter" else dict(volume=.9)
    assert "stale_target" in call(tool, track_index=0, error=True, **args)
    assert param.value == .4
