"""Exercise the compact tools through MCP in memory, without a Live socket."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from MCP_Server import live9
from tests.test_integrated_mixer import Param
from tests.test_live9_notes import LegacyClip
from tests.test_remote_script_bridge import _load_script_module, make_instance


def call(tool, *, error=False, **params):
    async def invoke():
        async with create_connected_server_and_client_session(live9.mcp) as client:
            return await client.call_tool(tool, params)

    result = asyncio.run(invoke())
    assert result.isError is error, result.content
    assert len(result.content) == 1 and result.content[0].type == "text"
    assert result.structuredContent is None  # No second copy in the MCP response.
    text = result.content[0].text
    if error:
        return text
    data = json.loads(text)
    assert text == json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return data


@pytest.fixture
def host(monkeypatch, tmp_path):
    """Keep both halves' real command handlers. Substitute the socket and Live objects."""
    safety = tmp_path / "safety.json"
    safety.write_text("{}")
    monkeypatch.setenv("ABLETON_MCP_SAFETY_CONFIG", str(safety))
    rs = _load_script_module()
    inst = make_instance(rs)
    clip = LegacyClip()
    mixer = SimpleNamespace(volume=Param(.6), panning=Param(.25, -1, 1), sends=[Param(.3)])
    controls = [Param(.25), Param(.625)]
    controls[0].name, controls[1].name = "Gain", "Mix"
    device = SimpleNamespace(name="Écho", parameters=controls)
    track = SimpleNamespace(name="Keys", clip_slots=[SimpleNamespace(clip=clip, has_clip=True)],
                            mixer_device=mixer, devices=[device], mute=True, solo=False, can_be_armed=False)
    inst._song = SimpleNamespace(name="Café ♫", tracks=[track], master_track=track, return_tracks=[],
                                 tempo=122.375, signature_numerator=7, signature_denominator=8)
    calls = []

    def exchange(name, params):
        calls.append((name, params))
        reply = inst._execute_command({"type": name, "params": params})
        if isinstance(reply, rs.DeferredOperation):
            result = reply.poll()
            assert result is not rs._WAIT_FOR_TICK
            reply.close()
            return result
        if reply["status"] == "error":
            raise live9.AbletonCommandError(reply["message"], reply["error"])
        return reply["result"]

    monkeypatch.setattr(live9, "_exchange", exchange)
    return SimpleNamespace(calls=calls, clip=clip, track=track, inst=inst)


def test_session_returns_one_compact_unicode_block_and_opt_in_details(host):
    summary = call("get_session_info")
    assert summary == dict(name="Café ♫", tempo=122.375, tracks=1, returns=0,
                           meter=[7, 8], playing=False, beat=0)
    detail = call("get_session_info", detail=True)
    assert "master_track" in detail and "loop" in detail


def test_compound_track_creation_is_one_edit_and_never_retried_on_timeout(monkeypatch):
    exchange = Mock(side_effect=[{"name": "Keys", "track_index": 4}, TimeoutError("Check the Set")])
    monkeypatch.setattr(live9, "_exchange", exchange)
    created = call("create_track", name="Keys", clip_length=4)
    assert created == dict(name="Keys", track_index=4, clip_index=0)
    exchange.assert_called_once_with("edit_structure", dict(action="create_track", name="Keys",
                                                          kind="midi", clip_length=4))
    assert "Check the Set" in call("create_track", name="Voice", kind="audio", error=True)
    assert exchange.call_count == 2
    assert exchange.call_args.args == ("edit_structure", dict(action="create_track", name="Voice", kind="audio"))


@pytest.mark.parametrize("restored", [True, False])
def test_failed_seek_retains_rollback_status_and_never_moves_again(monkeypatch, restored):
    exchange = Mock(side_effect=live9.AbletonCommandError(
        "Readback mismatch for current_song_time", {"details": {"rollback_complete": restored}}))
    monkeypatch.setattr(live9, "_exchange", exchange)
    result = call("arrangement", action="seek", beat=4, error=True)
    assert "get_session_info" in result and "rollback_complete" in result
    assert "Audio Preferences" in result
    assert ("4.001" in result) is restored
    exchange.assert_called_once_with("set_current_song_time", {"time": 4})


def test_browse_returns_only_requested_page_and_usable_fallback_path(host):
    children = [SimpleNamespace(name=name, is_loadable=True) for name in ("Analog", "Operator")]
    instruments = SimpleNamespace(name="Instruments", children=children)
    host.inst.application = lambda: SimpleNamespace(browser=SimpleNamespace(instruments=instruments))
    first = call("browse", limit=1)
    second = call("browse", limit=1, offset=first["next_offset"])
    assert first["items"] == [["Analog", True, "instruments/Analog"]]
    assert second["items"] == [["Operator", True, "instruments/Operator"]]
    assert "next_offset" not in second
    assert "1..100" in call("browse", limit=101, error=True)


def test_cached_non_folder_query_root_uses_bounded_page_fallback(monkeypatch):
    exchange = Mock(side_effect=[
        {"results": [], "visited": 1, "truncated": False},
        {"items": [dict(name="Hat", kind="sample")], "next_offset": 100},
        {"items": [dict(name="Rock Kit.adg", kind="preset", uri="query:kit", is_loadable=True)]}])
    monkeypatch.setattr(live9, "_exchange", exchange)
    r = call("search_browser", category="drums", query="rock kit", kind="preset")
    assert r["results"] == [["drums/Rock Kit.adg", True, "query:kit", "preset"]]
    assert r["truncated"] and exchange.call_count == 3


def test_notes_batch_is_one_write_and_preserves_precision(host):
    target = dict(track_index=0, clip_index=0)
    rows = [[63, 5 + 1/3, 1/6, 99], [64, 6.5, .5, 87, True]]
    key = call("get_notes", limit=1, **target)["edit_key"]
    assert call("add_notes_to_clip", notes=rows, edit_key=key, **target) == dict(target, added=2, verified=True)
    assert [name for name, params in host.calls] == ["get_notes", "add_notes_to_clip"]
    assert host.clip.rows[-2:] == [tuple(rows[0] + [False]), tuple(rows[1])]
    assert "Note 1" in call("add_notes_to_clip", notes=[rows[0], [65]], edit_key=key, error=True, **target)
    assert len(host.calls) == 2


def test_paged_note_edit_stale_key_returns_tool_error_without_replay(host):
    target = dict(track_index=0, clip_index=0)
    first = call("get_notes", limit=1, **target)
    second = call("get_notes", offset=first["next_offset"], limit=1, **target)
    assert first["count"] == 2 and second["notes"] == [[1, 62, 7.5, .5, 80, True]]
    assert first["edit_key"] == second["edit_key"] and "next_offset" not in second
    edit = dict(target, edit_key=second["edit_key"], notes=[dict(note_id=1, velocity=83)])
    assert call("modify_notes", **edit) == dict(target, modified=1, verified=True)
    assert host.clip.rows[1][3] == 83
    error = call("modify_notes", error=True, **edit)
    assert "stale" in error and "get_notes" in error
    assert host.clip.replacements == 1
    assert [name for name, _ in host.calls] == ["get_notes", "get_notes", "modify_notes", "modify_notes"]


def test_parameter_write_reads_only_target_then_sends_guarded_edit(host):
    target = dict(track_index=0, device_index=0)
    page = call("get_device_parameters", limit=1, **target)
    assert page["count"] == 2 and page["next_offset"] == 1
    assert len(page["parameters"]) == 1 and page["parameters"][0][:3] == [0, "Gain", .25]
    updated = call("set_device_parameter", parameter_index=1, value=.125, **target)
    assert updated["name"] == "Mix" and updated["value"] == .125
    assert host.calls[-2] == ("get_parameter_page", dict(target, offset=1, limit=1))
    command, params = host.calls[-1]
    assert command == "set_device_parameter_value"
    assert params["expected_value"] == .625
    assert {"target_id", "device_id", "parameter_id"} <= params.keys()
    assert [param.value for param in host.track.devices[0].parameters] == [.25, .125]


def test_mixer_read_is_pure_and_zero_false_survive_compaction(host):
    host.inst._song.return_tracks = [SimpleNamespace(name="Return A")]
    assert call("mixer", track_index=0)["mute"] is True
    assert host.calls == [("get_mixer_state", {"track_index": 0})]
    result = call("mixer", track_index=0, mute=False, panning=0, sends={"0": 0})
    assert result["mute"] is False and result["panning"] == 0 and result["sends"] == [0]
    assert host.calls[-1][0] == "set_track_mixer"
    args = host.calls[-1][1]
    assert args["expected_mixer"] == {"mute": True, "panning": .25, "sends": {"0": .3}}
    assert args["expected_return_ids"]["0"]


def test_disarm_is_stopped_only_and_never_arms_a_track(host):
    host.track.can_be_armed = host.track.arm = True
    host.inst._song.is_playing = True
    assert "Stop playback" in call("mixer", track_index=0, disarm=True, error=True)
    assert host.track.arm is True
    host.inst._song.is_playing = False
    assert call("mixer", track_index=0, disarm=True)["armed"] is False
    assert host.track.arm is False
    assert host.calls[-1][1]["expected_mixer"] == {"arm": True}
    assert call("mixer", track_index=0, disarm=True)["armed"] is False
    assert host.calls[-1][0] == "get_mixer_state"
    assert "regular tracks" in call("mixer", track_index=0, track_type="master", disarm=True, error=True)


def test_wrong_script_blocks_first_edit_and_disconnects(monkeypatch):
    connection = live9.AbletonConnection("unused", 0)
    connection.send_command = Mock(return_value={"script_version": "old"})
    connection.disconnect = Mock()
    monkeypatch.setattr(live9, "connection", connection)
    with pytest.raises(live9.ToolError, match="installer"):
        asyncio.run(live9.create_track("Keys", clip_length=4))
    connection.send_command.assert_called_once_with("get_script_info")
    connection.disconnect.assert_called_once()


def test_rejected_handshake_never_permits_a_later_edit(monkeypatch):
    connection = live9.AbletonConnection("unused", 0)
    calls = []
    def old_script(command, params=None):
        calls.append(command)
        connection.sock = Mock()
        raise live9.AbletonCommandError("Unknown command")
    monkeypatch.setattr(live9, "connection", connection)
    monkeypatch.setattr(connection, "send_command", old_script)
    for _ in range(2):
        with pytest.raises(live9.ToolError, match="Unknown command"):
            asyncio.run(live9.create_track("Keys"))
        assert connection.sock is None
    assert calls == ["get_script_info", "get_script_info"]


def test_set_change_can_retry_inspection_but_never_edits_or_their_preflight(monkeypatch):
    exchange = Mock(side_effect=[ConnectionError("reloading"), {"tempo": 92},
                                 ConnectionError("reset"), ConnectionError("reset")])
    monkeypatch.setattr(live9, "_exchange", exchange)
    assert asyncio.run(live9.send("get_session_info")) == {"tempo": 92}
    for command in ("create_clip", "get_mixer_state"):
        with pytest.raises(live9.ToolError, match="reset"):
            asyncio.run(live9.send(command))
    assert exchange.call_count == 4
