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
