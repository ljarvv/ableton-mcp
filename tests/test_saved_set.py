"""Read saved Arrangement data without opening Live or following media references."""
import gzip

import pytest

from MCP_Server import saved_set
from tests.test_compact_tools import call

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


def test_session_checkpoint_is_separate_verified_and_never_overwrites(tmp_path, monkeypatch):
    import json
    from pathlib import Path
    from MCP_Server import live9

    snapshot = {"schema": "ableton_mcp_snapshot_v2", "session": {"is_playing": False},
                "tracks": [{"name": "Clavé", "clip_slots": [
                    {"has_clip": True, "clip": {"notes": [{"pitch": 48}]}}]}]}
    def read(command, params):
        assert command in ("get_session_info", "get_session_snapshot")
        return snapshot if command == "get_session_snapshot" else snapshot["session"]

    monkeypatch.setattr(live9, "_exchange", read)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert "letters" in call("save_checkpoint", label="../outside", error=True)
    first = call("save_checkpoint", label="Band")
    second = call("save_checkpoint", label="Band")
    assert first["notes"] == first["tracks"] == first["clips"] == 1
    assert first["checkpoint"] != second["checkpoint"]
    assert json.loads(Path(first["checkpoint"]).read_text(encoding="utf8")) == snapshot
    snapshot["session"]["is_playing"] = True
    assert "Stop playback" in call("save_checkpoint", error=True)
