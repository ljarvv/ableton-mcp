"""Live 9 browser shapes, target selection and bounded lookups."""
from types import SimpleNamespace as NS

import pytest

from tests.test_remote_script_bridge import _load_script_module, make_instance


def host(rs=None, **roots):
    rs = rs or _load_script_module()
    browser = NS(**roots)
    inst = make_instance(rs, application=NS(browser=browser))
    track = NS(name="Keys", devices=[])
    view = NS(selected_track=object())
    inst._song = NS(view=view, tracks=[track])

    def load(item):
        assert view.selected_track is track
        track.devices.append(NS(name=item.name, parameters=[]))

    browser.load_item = load
    return inst, browser


class LazyFolder:
    name = "Instruments"
    is_folder = True

    def __init__(self):
        self.visited = []

    @property
    def children(self):
        raise AssertionError("The lazy Live browser must not be materialized")

    @property
    def iter_children(self):
        for i in range(10000):
            self.visited.append(i)
            yield NS(name="Rack%d" % i, uri="preset:%d" % i, is_loadable=True, is_folder=False)


def test_listing_pages_lazy_children_and_validates_bounds():
    folder = LazyFolder()
    inst, _ = host(instruments=folder)
    page = inst._execute_command_body({"type": "get_browser_items_at_path", "params": {
        "path": "Instruments", "offset": 3, "limit": 2}})["result"]
    assert [row["name"] for row in page["items"]] == ["Rack3", "Rack4"]
    assert page["next_offset"] == 5
    assert folder.visited == list(range(6))  # Includes one lookahead item.
    for offset, limit in [(-1, 10), (0, 101), (True, 1), (0, 0), (5000, 1)]:
        with pytest.raises(ValueError):
            inst.get_browser_items_at_path("instruments", offset, limit)


def test_unicode_path_fallback_load_and_restore_selection():
    effect = NS(name="Écho", is_loadable=True)
    inst, _ = host(audio_effects=NS(name="Audio Effects", children=[effect]))
    page = inst.get_browser_items_at_path("audio_effects")
    assert page["next_offset"] is None
    path = page["items"][0]["uri"]
    assert path == "audio_effects/Écho"
    selected = inst._song.view.selected_track
    op = inst._load_instrument_or_effect(0, path)
    result = op.poll()
    op.close()
    assert result["track_index"] == 0 and result["new_devices"] == ["Écho"]
    assert inst._song.view.selected_track is selected


def test_search_prioritizes_native_devices_and_keeps_nested_uris():
    preset = NS(name="Operator Brass", is_loadable=True, uri="preset:101")
    target = NS(name="Operator", children=[preset], is_loadable=True, uri="device:Operator")
    inst, browser = host(instruments=NS(name="Instruments", children=[
        NS(name="Analog", children=[NS(name="Operator Pad")]), target]))
    result = inst._cmd_search_browser({"query": "operator", "max_results": 1}).poll()
    assert result["results"][0]["path"] == "instruments/Operator"
    uri = inst._cmd_search_browser({"query": "brass"}).poll()["results"][0]["uri"]
    browser.instruments = LazyFolder()
    op = inst._load_browser_item(0, uri)
    assert op.poll()["new_devices"] == ["Operator Brass"]
    op.close()
    assert browser.instruments.visited == []


def test_live9_non_folder_query_root_still_has_children():
    item = NS(name="BritishVintage.adg", uri="query:Drums#FileId_1", is_loadable=True)
    root = NS(name="Drums", is_folder=False, is_device=False, children=[item])
    inst, _ = host(drums=root)
    result = inst._cmd_search_browser(dict(category="drums", query="british", kind="preset")).poll()
    assert result["results"][0]["uri"] == item.uri
    assert result["visited"] == 2


def test_no_recursive_load_scan_and_no_load_during_hotswap():
    folder = LazyFolder()
    inst, browser = host(instruments=folder)
    with pytest.raises(ValueError, match="Search"):
        inst._load_browser_item(0, "preset:9000")
    assert len(folder.visited) == 256
    browser.hotswap_target = object()
    with pytest.raises(ValueError, match="Hot-Swap"):
        inst._load_browser_item(0, "instruments/Rack1")
    assert not inst._song.tracks[0].devices


def test_missing_category_and_missing_loading_capability():
    inst, browser = host()
    with pytest.raises(ValueError, match="unavailable"):
        inst.get_browser_items_at_path("midi_effects")
    del browser.load_item
    with pytest.raises(ValueError, match="loading is unavailable"):
        inst._load_browser_item(0, "instruments/Operator")


def test_legacy_browser_commands_are_connected():
    device = NS(name="Operator", is_device=True, is_loadable=True)
    inst, _ = host(instruments=NS(name="Synths", children=[device, NS(name="Presets")]))
    categories = inst._execute_command_body({"type": "get_browser_categories"})["result"]
    assert categories["available_categories"] == ["instruments"]
    page = inst._execute_command_body({"type": "get_browser_items", "params": {
        "path": "instruments", "item_type": "device"}})["result"]
    assert [item["name"] for item in page["items"]] == ["Operator"]
    info = inst._execute_command_body({"type": "get_browser_item", "params": {
        "path": "instruments/Operator"}})["result"]
    assert info["found"] and info["item"]["is_loadable"]


def test_native_device_needs_chain_change_not_parameter_motion():
    rs = _load_script_module()
    device = NS(name="Utility", is_device=True, is_loadable=True)
    inst, browser = host(rs, audio_effects=NS(name="Effects", children=[device]))
    automated = NS(value=1)
    track = inst._song.tracks[0]
    track.devices.append(NS(name="Analog", parameters=[automated]))
    browser.load_item = lambda item: None
    op = inst._load_browser_item(0, "audio_effects/Utility")
    automated.value = 2
    assert op.poll() is rs._WAIT_FOR_TICK
    track.devices.append(NS(name="Utility"))
    result = op.poll()
    op.close()
    assert result["device_indices"] == [1]


def test_preset_parameter_motion_removal_and_reorder_cannot_confirm_load():
    rs = _load_script_module()
    item = NS(name="Echo.adv", is_loadable=True, is_device=False)
    inst, browser = host(rs, audio_effects=NS(children=[item]))
    track = inst._song.tracks[0]
    selected = inst._song.view.selected_track
    automated = NS(value=.2)
    track.devices = [NS(name="Utility", parameters=[automated]), NS(name="EQ", parameters=[])]
    browser.load_item = lambda item: None
    op = inst._load_browser_item(0, "audio_effects/Echo.adv")
    automated.value = .8
    assert op.poll() is rs._WAIT_FOR_TICK
    track.devices.reverse()
    assert op.poll() is rs._WAIT_FOR_TICK
    track.devices.pop()
    with pytest.raises(rs.CommandFailure, match="Inspect the target"):
        for _ in range(op.max_ticks):
            op.poll()
    op.close(failed=True)
    assert inst._song.view.selected_track is selected


@pytest.mark.parametrize("category", ["instruments", "sounds", "drums"])
def test_instrument_replacement_refused_for_cached_uri_but_effect_allowed(category):
    preset = NS(name="Bass.adv", uri="preset:bass", is_loadable=True)
    effect = NS(name="Utility", is_loadable=True, is_device=True)
    inst, _ = host(audio_effects=NS(name="Audio Effects", children=[effect]),
                   **{category: NS(name=category, children=[preset])})
    inst.get_browser_items_at_path(category)
    track = inst._song.tracks[0]
    track.has_midi_input = track.has_audio_output = True
    track.devices = [NS(name="Operator")]
    with pytest.raises(ValueError, match="fresh MIDI track"):
        inst._load_browser_item(0, preset.uri)
    op = inst._load_browser_item(0, "audio_effects/Utility")
    assert op.poll()["device_indices"] == [1]
    op.close()


@pytest.mark.parametrize("frozen", [True, False])
def test_sound_guards_precede_selection_load_and_simpler_edits(frozen):
    item = NS(name="Utility", is_device=True, is_loadable=True)
    inst, browser = host(audio_effects=NS(children=[item]))
    track = inst._song.tracks[0]
    dev = NS(name="Chops", class_name="OriginalSimpler", voices=4)
    track.devices = [dev]
    track.is_frozen = frozen
    inst._song.session_record = not frozen
    del inst._song.view  # Guard must precede even reading the selection.
    msg = "Unfreeze" if frozen else "Stop recording"
    with pytest.raises(ValueError, match=msg):
        inst._load_browser_item(0, "audio_effects/Utility")
    args = dict(target_id=inst._identity_for(track), device_id=inst._identity_for(dev), voices=8)
    with pytest.raises(ValueError, match=msg):
        inst._cmd_edit_simpler(args)
    assert dev.voices == 4 and track.devices == [dev]
