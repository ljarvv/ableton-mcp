"""Read saved Arrangement data without opening Live or following media references."""
import gzip

import pytest

from MCP_Server import saved_set
from tests.test_compact_tools import call, host

SET = """<Ableton Creator="Ableton Live 9.7.7"><LiveSet>
<Tracks><ReturnTrack/><AudioTrack><Name><EffectiveName Value="Vox"/></Name>
<DeviceChain><MainSequencer><Sample><ArrangerAutomation><Events>
<AudioClip><CurrentStart Value="3.5"/><CurrentEnd Value="7"/>
<Name Value="Écho"/><SampleRef><FileRef><Name Value="D:\\Secret\\v.wav"/></FileRef></SampleRef></AudioClip>
</Events></ArrangerAutomation></Sample></MainSequencer></DeviceChain></AudioTrack></Tracks>
<Locators><Locators><Locator><Time Value="3.5"/><Name Value="Verse"/></Locator>
<Locator><Time Value="7"/><Name Value="Chorus"/></Locator></Locators></Locators>
<MasterTrack><DeviceChain><Mixer><Tempo><ArrangerAutomation><Events>
<FloatEvent Time="-63072000" Value="100"/><FloatEvent Time="0" Value="121.75"/>
</Events></ArrangerAutomation></Tempo></Mixer></DeviceChain></MasterTrack>
</LiveSet></Ableton>"""


def test_saved_pages_are_read_only_and_distinct_from_active_state(tmp_path):
    path = tmp_path / "song.als"
    blob = gzip.compress(SET.encode())
    path.write_bytes(blob)
    def read(**args):
        return call("saved_arrangement", path=str(path), **args)
    clips = read(track_index=0)
    assert clips["source"] == "saved file only"
    assert clips["rows"] == [[0, "Vox", "Audio", 3.5, 7, "Écho", "v.wav"]]
    first = read(view="locators", limit=1)
    assert first["rows"] == [[3.5, "Verse"]]
    assert read(view="locators", offset=first["next_offset"])["rows"] == [[7, "Chorus"]]
    assert read(view="tempo")["rows"] == [[0, 121.75]]
    assert "out of range" in read(track_index=8, error=True)
    assert path.read_bytes() == blob


def test_saved_file_constraints_and_invalid_content(tmp_path, monkeypatch):
    for invalid in ("song.als", "\\\\host\\share\\song.als", str(tmp_path / "song.wav")):
        with pytest.raises(saved_set.ToolError, match="local path"):
            saved_set._read(invalid)
    path = tmp_path / "song.als"
    for blob in (b"corrupt", gzip.compress(b"<!DOCTYPE Ableton>" + SET.encode()),
                 gzip.compress(SET.replace("9.7", "12.7").encode())):
        path.write_bytes(blob)
        assert call("saved_arrangement", path=str(path), error=True)
    monkeypatch.setattr(saved_set, "MAX_XML", 128)
    path.write_bytes(gzip.compress(SET.encode()))
    assert "64 MiB" in call("saved_arrangement", path=str(path), error=True)


def test_compare_saved_midi_checks_velocity_mute_and_placement(tmp_path, host):
    path = tmp_path / "check.als"
    track = """<MidiTrack><DeviceChain><MainSequencer><ClipTimeable><ArrangerAutomation><Events>
    <MidiClip><CurrentStart Value="4"/><Notes><KeyTracks>
    <KeyTrack><MidiKey Value="60"/><Notes><MidiNoteEvent Time="4.5" Duration="0.25"
       Velocity="98" IsEnabled="true"/></Notes></KeyTrack>
    <KeyTrack><MidiKey Value="62"/><Notes><MidiNoteEvent Time="7.5" Duration="0.5"
       Velocity="80" IsEnabled="false"/></Notes></KeyTrack>
    </KeyTracks></Notes></MidiClip></Events></ArrangerAutomation></ClipTimeable></MainSequencer>
    </DeviceChain></MidiTrack>"""
    blob = gzip.compress(SET.replace("<Tracks>", "<Tracks>" + track).encode())
    path.write_bytes(blob)
    report = call("saved_arrangement", path=str(path), compare=[[0, 0, 4], [0, 0, 8]])
    assert report["matched_notes"] == 2 and report["matched_clips"] == 1
    assert report["issues"][0][0] == [0, 0, 8]
    assert all(cmd.startswith("get_") for cmd, _ in host.calls)
    for changed in ((60, 4.5, .25, 97, False), (60, 4.5, .25, 98, True)):
        host.track.clip_slots[0].clip.rows[0] = changed
        assert call("saved_arrangement", path=str(path), compare=[[0, 0, 4]])["matched_notes"] == 0
    assert "1–16" in call("saved_arrangement", path=str(path), compare=[[0, -1, 4]], error=True)
    assert path.read_bytes() == blob


def test_session_checkpoint_is_separate_verified_and_never_overwrites(tmp_path, monkeypatch):
    import json
    from pathlib import Path
    from MCP_Server import live9

    snapshot = {"schema": "ableton_mcp_snapshot_v2", "session": {"is_playing": False},
                "tracks": [{"name": "Clavé", "clip_slots": [
                    {"has_clip": True, "clip": {"notes": [{"pitch": 48}]}}]}]}
    def read(command, params):
        assert command in ("get_session_info", "get_session_snapshot")
        if command == "get_session_snapshot":
            assert params["strict"] is True
        return snapshot if command == "get_session_snapshot" else snapshot["session"]

    monkeypatch.setattr(live9, "_exchange", read)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert "letters" in call("save_checkpoint", label="../outside", error=True)
    first = call("save_checkpoint", label="Band")
    second = call("save_checkpoint", label="Band")
    assert first["notes"] == first["tracks"] == first["clips"] == 1
    assert first["checkpoint"] != second["checkpoint"]
    assert first["status"] == "unverified" and "UNVERIFIED" in first["checkpoint"]
    assert json.loads(Path(first["checkpoint"]).read_text(encoding="utf8")) == snapshot
    snapshot.update(strict=True, omissions=["instrument rack"], omission_count=1)
    assert "Incomplete strict" in call("save_checkpoint", error=True)
    snapshot.update(set_id="set", include_notes=True, include_params=True)
    partial = call("save_checkpoint", label="Band")
    assert partial["status"] == "partial" and partial["omissions"] == 1 and "PARTIAL" in partial["checkpoint"]
    snapshot.update(omissions=[], omission_count=0)
    assert call("save_checkpoint", label="Band")["status"] == "checked"
    snapshot["tracks"][0]["clip_slots"][0]["clip"].update(is_midi_clip=True, note_count=2)
    assert "Incomplete MIDI" in call("save_checkpoint", error=True)
    snapshot["session"]["is_playing"] = True
    assert "Stop playback" in call("save_checkpoint", error=True)
