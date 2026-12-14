"""Exercise the local profile's workflow tools through MCP with Live 9 doubles."""
import socket
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from MCP_Server import live9
from tests.test_compact_tools import call, host  # noqa: F401
from tests.test_remote_script_bridge import _load_script_module, make_instance


def test_set_reload_recovers_busy_exclusive_listener_without_blocking(monkeypatch):
    rs = _load_script_module()
    monkeypatch.setattr(rs, "HOST", "127.0.0.1")
    now = [100]
    monkeypatch.setattr(rs, "_command_clock", lambda: now[0])
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    rs.DEFAULT_PORT = listener.getsockname()[1]
    inst = make_instance(rs)
    inst.running = False
    inst.server = inst.server_thread = None
    inst._listen_after = None
    inst._listen_delay = .25
    inst.log_message = Mock()
    try:
        inst.start_server()
        assert inst._listen_after == 100.25 and not inst.running
        inst.update_display()
        assert inst._listen_after == 100.25
        now[0] += .25
        inst.update_display()
        assert inst._listen_after == 100.75 and inst.log_message.call_count == 1
        listener.close()
        now[0] += .5
        inst.update_display()
        assert inst.running and inst._listen_after is None
        with socket.create_connection(("127.0.0.1", rs.DEFAULT_PORT), timeout=2):
            worker = inst.server_thread
            inst.update_display()
            assert inst.server_thread is worker
    finally:
        listener.close()
        inst.disconnect()
    worker.join(1)
    assert not worker.is_alive()
    inst._listen_after = 1
    inst.update_display()
    assert not inst.running


def test_old_script_after_upgrade_allows_reads_and_blocks_writes(monkeypatch):
    bridge = live9.AbletonConnection("unused", 0)
    info = dict(script_version="1.9.2-live9", protocol_version=1, host_features={},
                capabilities=["get_session_info", "load_browser_item"])
    bridge.send_command = Mock(side_effect=[info, {"tempo": 155}, info])
    monkeypatch.setattr(live9, "connection", bridge)
    assert live9._exchange("get_session_info", {}) == {"tempo": 155}
    with pytest.raises(live9.ToolError, match="Setup-Live9"):
        live9._exchange("load_browser_item", {"item_uri": "samples/drum.wav"})
    assert bridge.send_command.call_count == 3


def test_classic_live9_routing_matches_exact_choice_and_checks_arm(host):
    t = host.track
    t.input_routings = ("Ext. In", "Resampling")
    t.current_input_routing = "Ext. In"
    t.input_sub_routings = ("1", "2")
    t.current_input_sub_routing = "1"
    target = dict(track_index=0, field="input_channel")
    page = call("routing", **target, limit=1)
    assert page["options"] == ["1"] and page["next_offset"] == 1
    args = dict(target, edit_key=page["edit_key"])
    assert "ambiguous" in call("routing", **args, choice="0", error=True)
    assert call("routing", **args, choice="2")["input_channel"] == "2"
    t.arm = t.can_be_armed = True
    assert "disarm" in call("routing", **args, choice="1", error=True)
    t.arm, t.implicit_arm = False, True
    assert "disarm" in call("routing", **args, choice="1", error=True)
    t.implicit_arm = False
    t.current_input_routing = "Resampling"
    assert "stale_target" in call("routing", **args, choice="1", error=True)
    assert t.current_input_sub_routing == "2"
    assert "unavailable" in call("routing", track_index=0, field="output_type", error=True)


def test_scene_management_follows_live_identities_and_blocks_recording(host):
    song = host.inst._song
    scene = SimpleNamespace(name="Verse", fire=Mock())
    song.scenes = [scene, SimpleNamespace(name="Outro")]
    assert call("scenes", limit=1) == dict(count=2, scenes=[[0, "Verse"]], next_offset=1)
    assert call("scenes", action="rename", name="Riff")["name"] == "Riff"
    assert scene.name == "Riff"
    song.session_record = True
    assert "recording" in call("scenes", action="fire", error=True)
    song.session_record = False
    host.track.arm = host.track.can_be_armed = True
    assert "Disarm" in call("scenes", action="fire", error=True)
    scene.fire.assert_not_called()
    host.track.arm = False
    assert call("scenes", action="fire")["scene_index"] == 0
    scene.fire.assert_called_once_with(False, False)
    song.create_scene = lambda index: song.scenes.append(SimpleNamespace(name=""))
    assert call("scenes", action="create", name="B") == {"name": "B", "scene_index": 2}


def test_copy_never_overwrites_and_meter_is_validated(host):
    slot = host.track.clip_slots[0]
    dest = SimpleNamespace(has_clip=False)
    host.track.clip_slots.append(dest)
    def copy(target):
        target.clip = SimpleNamespace(name="Copy")
        target.has_clip = True
    slot.duplicate_clip_to = copy
    args = dict(track_index=0, clip_index=0, destination_index=1)
    assert call("copy_clip", **args)["name"] == "Copy"
    assert "occupied" in call("copy_clip", **args, error=True)
    assert call("song_settings")["meter"] == [7, 8]
    assert "Denominator" in call("song_settings", meter=[5, 3], error=True)
    assert call("song_settings", meter=[5, 4])["meter"] == [5, 4]


def test_master_and_return_controls(host):
    host.inst._song.return_tracks = [host.track]
    assert call("mixer", track_index=0, track_type="return", volume=.25)["volume"] == .25
    result = call("mixer", track_index=0, track_type="master", panning=.125)
    assert result["panning"] == .125 and "mute" not in result
    assert "unsupported" in call("mixer", track_index=0, track_type="master", mute=True, error=True)
    host.track.mixer_device.sends[0].automation_state = 1
    assert "automation" in call("mixer", track_index=0, volume=.5, sends={"0": .9}, error=True)
    assert host.track.mixer_device.volume.value == .25


def test_recording_blocks_launch_and_arrangement_edits(host):
    song = host.inst._song
    song.record_mode = True
    song.start_playing = Mock()
    slot = host.track.clip_slots[0]
    slot.fire = Mock()
    host.track.duplicate_clip_to_arrangement = Mock()
    assert "recording" in call("playback", action="start", error=True)
    args = dict(track_index=0, clip_index=0)
    assert "recording" in call("playback", action="fire_clip", **args, error=True)
    assert "Confirm" in call("arrangement", action="copy_clip", beat=0, **args, error=True)
    assert "recording" in call("arrangement", action="copy_clip", beat=0, destination_confirmed=True, **args, error=True)
    assert "recording" in call("mixer", track_index=0, volume=.1, error=True)
    song.start_playing.assert_not_called()
    slot.fire.assert_not_called()
    host.track.duplicate_clip_to_arrangement.assert_not_called()


def test_mixer_policy_covers_automation_as_well_as_static_knobs(host, monkeypatch, tmp_path):
    policy = tmp_path / "disable_mixer.json"
    policy.write_text('{"allow":{"mixer":false}}')
    monkeypatch.setenv("ABLETON_MCP_SAFETY_CONFIG", str(policy))
    assert "refuses mixer" in call("write_clip_automation", track_index=0, clip_index=0, device_path=[],
                                   parameter_index=0, edit_key=["x"] * 4, steps=[[0, 1, .3]], error=True)
