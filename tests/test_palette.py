"""No Live process. Exercise the compact MCP tools with Live 9-shaped objects."""
from types import SimpleNamespace as NS

import pytest

from tests.test_compact_tools import call, host
from tests.test_live9_browser import host as browser_host


def folder(name, *children):
    return NS(name=name, children=children, is_folder=True, is_loadable=False)


def test_places_and_scoped_word_search_ignore_order_and_case(host):
    sample = NS(name="Clap Soft.wav", uri="file:clap", is_loadable=True)
    preset = NS(name="Clap Soft.adg", uri="file:clap.adg", is_loadable=True)
    user = folder("Vintage Breaks", folder("Été 808", sample, preset))
    browser = NS(user_folders=[folder("Other", sample), user], legacy_libraries=[folder("Live 8")],
                 plugins=folder("Plug-ins", NS(name="Strings", uri="query:Plugins#VST:Custom:Strings", is_loadable=True)))
    host.inst.application = lambda: NS(browser=browser)
    roots = call("browse", path="")["roots"]
    assert set(roots) == {"user_folders", "legacy_libraries", "plugins"}
    assert call("browse", path="Legacy Libraries")["items"][0][0] == "Live 8"
    assert call("browse", path="Plug-ins", kinds=True)["items"] == [
        ["Strings", True, "query:Plugins#VST:Custom:Strings", "device"]]
    args = dict(category="User Folders/Vintage Breaks", query="Soft 808 CLAP")
    result = call("search_browser", kind="sample", **args)
    assert result["results"] == [["User Folders/Vintage Breaks/Été 808/Clap Soft.wav",
                                  False, "file:clap", "sample"]]
    assert call("search_browser", kind="preset", **args)["results"][0][1:] == [True, "file:clap.adg", "preset"]
    assert "Unknown" in call("search_browser", kind="anything", error=True, **args)


@pytest.mark.parametrize("name,uri", [
    ("Crash.wav", "file:100"), ("Open", "file:///sounds/Open%2EAIF?source=local"),
    ("Pad.als", "file:4"), ("Intro.alc", "file:5"), ("MIDI.mid", "file:6"),
    ("Piano", "sample:piano"), ("Mystery", "opaque:1234"),
])
def test_device_load_refuses_mixed_folder_media_even_if_live_marks_loadable(name, uri):
    item = NS(name=name, uri=uri, is_loadable=True)
    inst, browser = browser_host(user_library=folder("User", item))
    browser.stop_preview = lambda: None
    browser.preview_item = lambda item: pytest.fail("Do not preview unsupported content")
    selected = inst._song.view.selected_track
    result = inst.get_browser_items_at_path("user_library")["items"][0]
    assert not result["is_loadable"]
    if result["kind"] != "sample":
        with pytest.raises(ValueError, match="sample or preset"):
            inst._cmd_preview_browser(dict(action="preview", uri=uri))
    for address in [uri, "user_library/" + name]:
        with pytest.raises(ValueError, match="Raw sample|identified device"):
            inst._load_browser_item(0, address)
    assert inst._song.view.selected_track is selected
    assert not inst._song.tracks[0].devices


def test_raw_sample_direct_uri_and_cached_uri_never_load():
    item = NS(name="Clap", uri="opaque:2", is_loadable=True)
    inst, _ = browser_host(samples=folder("Samples", item))
    with pytest.raises(ValueError, match="drag it into Simpler"):
        inst._load_browser_item(0, item.uri)
    info = inst._get_browser_item(item.uri, "instruments/Operator")
    assert info["item"]["kind"] == "sample"
    with pytest.raises(ValueError, match="drag it into Simpler"):
        inst._load_browser_item(0, item.uri)


def test_preview_and_stop_honor_playback_policy_and_never_load(host, monkeypatch, tmp_path):
    calls = []
    sample = NS(name="Kick.wav", uri="opaque:3", is_loadable=False)
    browser = NS(samples=folder("Samples", sample), preview_item=calls.append,
                 load_item=lambda item: pytest.fail("Preview must not load a file"))
    host.inst.application = lambda: NS(browser=browser)
    args = dict(action="preview", uri="samples/Kick.wav")
    assert "unavailable" in call("preview_browser", error=True, **args)
    browser.stop_preview = lambda: calls.append("stop")
    assert call("preview_browser", **args)["preview"] == "requested"
    assert call("preview_browser", action="stop")["preview"] == "stop_requested"
    policy = tmp_path / "preview.json"
    policy.write_text('{"allow":{"playback":false}}')
    monkeypatch.setenv("ABLETON_MCP_SAFETY_CONFIG", str(policy))
    assert "refuses playback" in call("preview_browser", error=True, **args)
    assert calls == [sample, "stop"]


def test_map_only_populated_pads_in_nested_rack_with_layer_indices(host):
    kick, noise, hat = (NS(name=n) for n in ("Kick", "Noise", "Hat"))
    rack = NS(name="My kit", can_have_drum_pads=True, chains=[noise, hat, kick],
              drum_pads=[NS(note=36, chains=[]),
                         NS(note=53, name="Body", chains=[kick, noise], mute=False, solo=True),
                         NS(note=95, name="Hat", chains=[hat], choke_group=1)])
    host.track.devices = [NS(can_have_chains=True, chains=[NS(devices=[rack])])]
    args = dict(track_index=0, device_path=[0, 0, 0], limit=1)
    first = call("drum_pads", **args)
    assert first["pads"] == [[53, "Body", [2, 0], 2, False, True, None]]
    assert first["count"] == 2
    last = call("drum_pads", offset=first["next_offset"], **args)
    assert last["pads"] == [[95, "Hat", [1], 1, None, None, 1]]
    assert "next_offset" not in last
    assert "Drum Rack" in call("drum_pads", track_index=0, error=True)
    assert "1..64" in call("drum_pads", track_index=0, device_path=[0, 0, 0], limit=65, error=True)


def test_simpler_inspection_optional_sample_rate_and_identity_guarded_controls(host):
    sample = NS(length=10240, file_path=r"C:\private\Cläp.aif", slices=[1, 42])
    device = NS(name="Chops", class_name="OriginalSimpler", sample=sample, voices=4,
                playback_mode=0, retrigger=True)
    host.track.devices = [device]
    read = call("simpler", track_index=0)
    assert read["sample"] == {"length": 10240, "name": "Cläp.aif", "slice_count": 2}
    assert "target_id" not in read and read["sample_loaded"]
    sample.sample_rate = 48000
    assert call("simpler", track_index=0)["sample"]["sample_rate"] == 48000
    assert "unavailable" in call("simpler", track_index=0, voices=8, slicing_playback_mode=2, error=True)
    assert device.voices == 4
    updated = call("simpler", track_index=0, voices=8, retrigger=False)
    assert updated["updated"] == {"voices": 8, "retrigger": False}
    assert (device.voices, device.retrigger) == (8, False)
    assert host.calls[-1][1]["device_id"] == host.inst._identity_for(device)
    assert host.calls[-1][1]["target_id"] == host.inst._identity_for(host.track)
    device.sample = None
    assert not call("simpler", track_index=0)["sample_loaded"]
