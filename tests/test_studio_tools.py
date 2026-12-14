"""Simulated Live 9 with real MCP dispatch. No connection to the running DAW."""
from copy import deepcopy
from types import SimpleNamespace as NS

import pytest

from MCP_Server import live9, studio
from tests.test_compact_tools import call, host
from tests.test_integrated_mixer import Param


def item(name, uri, *children):
    return NS(name=name, uri=uri, is_device=uri.startswith("device:"), is_loadable=bool(uri),
              is_folder=not uri, children=list(children))


@pytest.fixture
def music(host):
    song = host.inst._song
    song.view = NS(selected_track=host.track)
    song.is_playing = False
    song.return_tracks = [host.track]
    host.track.has_midi_input = True
    host.track.has_audio_input = False
    host.track.devices[0].class_name = "Echo"
    host.track.clip_slots = []

    def append(index):
        assert index == -1
        track = deepcopy(host.track)
        track.devices = []
        track.name = "New"
        song.tracks.append(track)

    def load(device):
        selected = song.view.selected_track
        gain, mix = Param(.2), Param(.41)
        gain.name, mix.name = "Gain", "Dry/Wet"
        selected.devices.append(NS(name=device.name, class_name=device.name, parameters=[gain, mix]))

    song.create_midi_track = append
    song.delete_track = song.tracks.pop
    organ = item("Organ3 Vintage.adv", "preset:organ")
    host.browser = NS(
        instruments=item("Instruments", "", item("Analog", "device:Analog")),
        sounds=item("Sounds", "", item("Piano & Keys", "", organ, item("Organ Soft.adv", "preset:soft"))),
        plugins=item("Plug-ins", "", item("Keys", "query:Plugins#VST:Keys"), item("Keys II", "au:keys")),
        audio_effects=item("Audio Effects", "", item("Chorus", "device:Chorus")),
        samples=item("Samples", "", item("Hat.wav", "sample:hat")),
        load_item=load)
    host.inst.application = lambda: NS(browser=host.browser)
    host.song = song
    return host


def test_find_sound_ranks_reuses_folder_and_invalidates_by_set_refresh_and_time(music, monkeypatch):
    query = dict(query="vintage organ", limit=1)
    first = call("find_sound", **query)
    assert first["matches"] == [["sounds/Piano & Keys/Organ3 Vintage.adv", "preset"]]
    assert first["cached"] is False and first["truncated"]
    music.browser.sounds.children[0].children[1].name = "Organ Warm.adv"
    old = call("find_sound", query="soft organ")
    assert old["cached"] and old["matches"][0][0].endswith("Organ Soft.adv")
    assert sum(k == "get_browser_items_at_path" for k, _ in music.calls) == 1
    new = call("find_sound", query="warm organ", refresh=True)
    assert not new["cached"] and new["matches"][0][0].endswith("Organ Warm.adv")
    music.song.master_track = deepcopy(music.track)
    assert not call("find_sound", **query)["cached"]
    monkeypatch.setattr(studio, "_TTL", 0)
    assert not call("find_sound", **query)["cached"]


def test_find_sound_bounds_and_mixed_content(music):
    plugins = call("find_sound", query="Keys", path="Plug-ins", kind="device")
    assert len(plugins["matches"]) == 2 and all(m[1] == "device" for m in plugins["matches"])
    assert call("find_sound", query="hat", path="samples", kind="sample")["matches"] == [
        ["samples/Hat.wav", "sample"]]
    assert call("find_sound", query="hat", kind="sample")["matches"] == [["samples/Hat.wav", "sample"]]
    music.browser.drums = item("Drums", "", *(item(f"Kit{n}", f"preset:{n}") for n in range(350)))
    result = call("find_sound", query="kit", limit=2)
    assert len(result["matches"]) == 2 and result["truncated"]
    assert len([p for c, p in music.calls if c == "get_browser_items_at_path" and p["path"] == "drums"]) == 3
    for kw in ({"limit": 17}, {"kind": "set"}, {"path": "drums//a"}):
        assert call("find_sound", query="kit", error=True, **kw)


def test_track_setup_is_one_use_and_restores_selection(music):
    args = dict(name="Orbital", instrument="instruments/Analog", effects=["audio_effects/Chorus"],
                patches=[[0, [["Gain", .4]]], [1, [[1, "Dry/Wet", .24]]]],
                mix={"panning": -.15, "volume": .42, "mute": True, "sends": {"0": .3}})
    preview = call("create_instrument_track", **args)
    assert preview["track_index"] == 1 and preview["check_after_load"] == [[0], [1]]
    assert len(music.song.tracks) == 1
    result = call("create_instrument_track", commit=preview["commit"])
    assert result["verified_controls"] == 2 and result["mixed"] and result["loaded"] == [[0, "Analog"], [1, "Chorus"]]
    new = music.song.tracks[1]
    assert new.name == "Orbital" and new.mixer_device.panning.value == -.15 and new.mute
    assert new.devices[0].parameters[0].value == .4 and new.devices[1].parameters[1].value == .24
    assert music.song.view.selected_track is music.track
    assert "used commit" in call("create_instrument_track", commit=preview["commit"], error=True)
    assert len(music.song.tracks) == 2


def test_create_guarded_against_browser_change_and_added_track(music):
    args = dict(name="Orbit", instrument="instruments/Analog")
    preview = call("create_instrument_track", **args)
    music.browser.instruments.children[0].uri = "device:Other"
    assert "changed" in call("create_instrument_track", commit=preview["commit"], error=True)
    preview = call("create_instrument_track", **args)
    music.song.create_midi_track(-1)
    assert "changed" in call("create_instrument_track", commit=preview["commit"], error=True)
    assert len(music.song.tracks) == 2


def test_design_validates_existing_track_id_device_and_controls(music):
    args = dict(track_index=0, patches=[[0, [["Mix", .68]]]], mix={"volume": .52})
    token = call("design_sound", **args)["commit"]
    original = music.track.devices[0]
    music.track.devices[0] = deepcopy(original)
    assert "changed" in call("design_sound", commit=token, error=True)
    token = call("design_sound", **args)["commit"]
    music.track.devices[0].parameters[1].value = .5
    assert "changed" in call("design_sound", commit=token, error=True)
    token = call("design_sound", **args)["commit"]
    music.track.mixer_device.volume.value = .58
    assert "changed" in call("design_sound", commit=token, error=True)
    assert not any(name in ("set_track_mixer", "set_device_patch") for name, _ in music.calls)
    preview = call("design_sound", **args)
    assert call("design_sound", commit=preview["commit"])["verified_controls"] == 1
    assert music.track.devices[0].parameters[1].value == .68 and music.track.mixer_device.volume.value == .52


def test_design_nested_existing_patch_and_add_effect(music):
    chain = NS(devices=[music.track.devices[0]])
    rack = NS(name="Cloud", class_name="InstrumentGroupDevice", chains=[chain], can_have_chains=True)
    music.track.devices = [rack]
    args = dict(track_index=0, patches=[[[0, 0, 0], [["Mix", .31]]], [1, [["Dry/Wet", .2]]]],
                effects=["audio_effects/Chorus"])
    preview = call("design_sound", **args)
    result = call("design_sound", commit=preview["commit"])
    assert result["loaded"] == [[1, "Chorus"]] and result["verified_controls"] == 2
    assert chain.devices[0].parameters[1].value == .31 and music.track.devices[1].parameters[1].value == .2


@pytest.mark.parametrize("extra", [
    {"instrument": "samples/Hat.wav"}, {"effects": ["instruments/Analog"]},
    {"patches": [[0, [["Gain", True]]]]}, {"patches": [[-1, [["Gain", .2]]]]},
    {"patches": [[0, [[0, "Gain", .2]]], [0, [["Mix", .3]]]]},
    {"patches": [[1, [["Gain", .2]]]]}, {"mix": {"volume": -5}}, {"mix": {"arm": True}},
    {"mix": {"sends": {"2": .5}}}, {"mix": {"mute": 1}}, {"mix": {"sends": {}}},
])
def test_invalid_create_plan_never_mutates(music, extra):
    args = dict(name="Orbital", instrument="instruments/Analog")
    args.update(extra)
    assert call("create_instrument_track", error=True, **args)
    assert len(music.song.tracks) == 1
    assert all(cmd.startswith("get_") for cmd, _ in music.calls)


def test_controls_refuse_automation_and_ambiguous_names(music):
    knobs = music.track.devices[0].parameters
    knobs[0].automation_state = 1
    args = dict(track_index=0, patches=[[0, [["Gain", .15]]]])
    assert "automated" in call("design_sound", **args, error=True)
    knobs[0].automation_state = 0
    knobs[1].name = "Gain"
    assert "ambiguous" in call("design_sound", **args, error=True)
    assert all(cmd.startswith("get_") for cmd, _ in music.calls)


def test_partial_failure_after_loading_never_applies_earlier_patch_or_replays(music):
    args = dict(name="Regolith", instrument="instruments/Analog", effects=["audio_effects/Chorus"],
                patches=[[0, [["Gain", .9]]], [1, [["missing", .5]]]])
    token = call("create_instrument_track", **args)["commit"]
    failure = call("create_instrument_track", commit=token, error=True)
    assert "Partial changes" in failure and "missing" in failure and "Chorus" in failure
    assert len(music.song.tracks[1].devices) == 2
    assert not any(c == "set_device_patch" for c, _ in music.calls)
    assert "used commit" in call("create_instrument_track", commit=token, error=True)


def test_timeout_during_load_reports_partial_progress(music, monkeypatch):
    exchange = live9._exchange
    calls = []

    def fail_on_second(name, params):
        if name == "load_browser_item":
            calls.append(params["item_uri"])
            if len(calls) == 2:
                raise TimeoutError("Outcome unknown")
        return exchange(name, params)

    monkeypatch.setattr(live9, "_exchange", fail_on_second)
    args = dict(name="Regolith", instrument="instruments/Analog", effects=["audio_effects/Chorus"])
    token = call("create_instrument_track", **args)["commit"]
    result = call("create_instrument_track", commit=token, error=True)
    assert "Partial changes" in result and "Outcome unknown" in result and "Analog" in result
    assert calls == ["instruments/Analog", "audio_effects/Chorus"]


def test_preview_while_playing_refuses_commit_until_stopped_and_then_rechecks(music):
    music.song.is_playing = True
    result = call("design_sound", track_index=0, patches=[[0, [["Gain", .64]]]])
    assert "Stop playback" in result["warning"]
    assert "Stop playback" in call("design_sound", commit=result["commit"], error=True)
    assert all(cmd.startswith("get_") for cmd, _ in music.calls)
    music.song.is_playing = False
    music.track.devices[0] = deepcopy(music.track.devices[0])
    assert "changed" in call("design_sound", commit=result["commit"], error=True)
    music.song.is_playing = True
    result = call("create_instrument_track", name="Plan", instrument="instruments/Analog")
    assert "Stop playback" in call("create_instrument_track", commit=result["commit"], error=True)
    music.song.is_playing = False
    assert call("create_instrument_track", commit=result["commit"])["loaded"] == [[0, "Analog"]]


def test_legacy_read_only_preview_has_no_commit_token(music, monkeypatch):
    exchange = live9._exchange

    def legacy(name, params):
        reply = exchange(name, params)
        if name == "get_script_info":
            reply.pop("set_id")
        return reply

    monkeypatch.setattr(live9, "_exchange", legacy)
    result = call("create_instrument_track", name="Plan", instrument="instruments/Analog")
    assert "commit" not in result and "Preview only" in result["warning"]
    assert all(cmd.startswith("get_") for cmd, _ in music.calls)


def test_legacy_can_preview_patches_and_mixes_without_return_guard_protocol(music, monkeypatch):
    exchange = live9._exchange

    def legacy(name, params):
        reply = exchange(name, params)
        if name == "get_script_info":
            reply.pop("guarded_controls")
            reply.pop("set_id")
        if name == "get_mixer_state":
            assert "with_return_ids" not in params
        return reply

    monkeypatch.setattr(live9, "_exchange", legacy)
    result = call("design_sound", track_index=0, patches=[[0, [["Mix", .4]]]], mix={"sends": {"0": .3}})
    assert "commit" not in result and "Preview only" in result["warning"]
    result = call("create_instrument_track", name="Pad", instrument="instruments/Analog", mix={"volume": .5})
    assert "commit" not in result and "Preview only" in result["warning"]
    assert all(cmd.startswith("get_") for cmd, _ in music.calls)


def test_rank_exact_matches_across_pages(music):
    presets = [item(f"Organ{n}", f"preset:{n}") for n in range(214)]
    presets.append(item("Vintage Organ", "preset:vintage"))
    music.browser.sounds.children[0].children = presets
    result = call("find_sound", query="vintage organ", limit=1)
    assert result["matches"] == [["sounds/Piano & Keys/Vintage Organ", "preset"]]
    assert "approximate" not in result
    assert len(music.calls) == 4  # master identity and three folder pages
    music.calls.clear()
    result = call("find_sound", query="organ", limit=1)
    assert result["cached"] and len(music.calls) == 1


def test_repeated_nested_preset_search_skips_recursion_and_refreshes(music):
    analog = music.browser.instruments.children[0]
    analog.children = [item("Nebula.adv", "preset:nebula")]
    first = call("find_sound", query="Nebula")
    assert first["matches"] == [["instruments/Analog/Nebula.adv", "preset"]]
    assert [c for c, _ in music.calls] == ["get_target_identity", "get_browser_items_at_path", "search_browser"]
    music.calls.clear()
    analog.children.clear()
    warm = call("find_sound", query="nebula")
    assert warm["matches"] == first["matches"] and warm["cached"] and len(music.calls) == 1
    refresh = call("find_sound", query="Nebula", refresh=True)
    assert not refresh["matches"] and not refresh["cached"]


def test_warm_parameter_index_scans_for_new_duplicate_using_filtered_pages(music):
    controls = []
    for n in range(171):
        p = Param(.2)
        p.name = f"Knob {n}"
        controls.append(p)
    music.track.devices[0].parameters = controls
    args = dict(track_index=0, patches=[[0, [["Knob 150", .5]]]])
    call("design_sound", **args)
    assert len([p for c, p in music.calls if c == "get_parameter_page"]) == 3
    music.calls.clear()
    call("design_sound", **args)
    reads = [p for c, p in music.calls if c == "get_parameter_page"]
    assert len(reads) == 2 and all(r["query"] == "Knob 150" for r in reads)
    controls[1].name = "Knob 150"
    assert "ambiguous" in call("design_sound", **args, error=True)
    music.calls.clear()
    call("design_sound", track_index=0, patches=[[0, [[150, "Knob 150", .5]]]])
    reads = [p for c, p in music.calls if c == "get_parameter_page"]
    assert len(reads) == 1 and reads[0]["offset"] == 150 and reads[0]["limit"] == 1


def test_reorder_during_load_prevents_addition_even_with_same_name_and_length(music, monkeypatch):
    exchange = live9._exchange

    def swapped(name, params):
        if name == "load_browser_item":
            music.track.devices[0] = deepcopy(music.track.devices[0])
        return exchange(name, params)

    monkeypatch.setattr(live9, "_exchange", swapped)
    key = call("design_sound", track_index=0, effects=["audio_effects/Chorus"])["commit"]
    assert "changed" in call("design_sound", commit=key, error=True)
    assert len(music.track.devices) == 1


def test_changed_knob_during_load_preserves_user_edit_and_reports_progress(music):
    load = music.browser.load_item

    def tweak(item):
        load(item)
        music.track.devices[0].parameters[0].value = .52

    music.browser.load_item = tweak
    token = call("design_sound", track_index=0, patches=[[0, [["Gain", .6]]]],
                 effects=["audio_effects/Chorus"])["commit"]
    out = call("design_sound", commit=token, error=True)
    assert "Controls changed" in out and "Chorus" in out
    assert music.track.devices[0].parameters[0].value == .52 and len(music.track.devices) == 2


def test_second_device_read_cannot_mask_user_edit_to_first(music, monkeypatch):
    music.track.devices.append(deepcopy(music.track.devices[0]))
    token = call("design_sound", track_index=0,
                 patches=[[0, [["Gain", .6]]], [1, [["Mix", .1]]]])["commit"]
    exchange = live9._exchange

    def tweak(name, params):
        if name == "get_parameter_page" and params["device_path"] == [1]:
            music.track.devices[0].parameters[0].value = .42
        return exchange(name, params)

    monkeypatch.setattr(live9, "_exchange", tweak)
    assert "Controls changed" in call("design_sound", commit=token, error=True)
    assert music.track.devices[0].parameters[0].value == .42
    assert [p["device_path"] for c, p in music.calls if c == "set_device_patch"] == [[0]]
    assert music.track.devices[1].parameters[1].value == .625


def test_return_bus_replaced_with_identical_return_before_commit(music):
    token = call("design_sound", track_index=0, mix={"sends": {"0": .8}})["commit"]
    music.song.return_tracks[0] = deepcopy(music.song.return_tracks[0])
    assert "changed" in call("design_sound", commit=token, error=True)
    assert not any(c == "set_track_mixer" for c, _ in music.calls)


def test_return_bus_replaced_after_instrument_load(music):
    load = music.browser.load_item

    def change_return(device):
        load(device)
        music.song.return_tracks[0] = deepcopy(music.song.return_tracks[0])

    music.browser.load_item = change_return
    token = call("create_instrument_track", name="Pad", instrument="instruments/Analog",
                 mix={"sends": {"0": .8}})["commit"]
    failure = call("create_instrument_track", commit=token, error=True)
    assert "Return tracks changed" in failure and "Analog" in failure
    assert len(music.song.tracks) == 2 and music.song.tracks[1].mixer_device.sends[0].value == .3


def test_user_fader_move_during_instrument_load_is_preserved(music):
    load = music.browser.load_item

    def adjust_volume(device):
        load(device)
        music.song.view.selected_track.mixer_device.volume.value = .25

    music.browser.load_item = adjust_volume
    token = call("create_instrument_track", name="Pad", instrument="instruments/Analog",
                 mix={"volume": .59})["commit"]
    failure = call("create_instrument_track", commit=token, error=True)
    assert "Mixer changed" in failure and "Analog" in failure
    assert music.song.tracks[1].mixer_device.volume.value == .25
    assert [p["expected_mixer"] for c, p in music.calls if c == "set_track_mixer"] == [{"volume": .6}]


def test_combined_patch_and_mixer_pass_same_tick_guards_without_extra_reads(music):
    music.track.devices.append(deepcopy(music.track.devices[0]))
    token = call("design_sound", track_index=0,
                 patches=[[0, [["Mix", .75], ["Gain", .55]]], [1, [["Gain", .33]]]],
                 mix={"mute": False, "volume": .4, "panning": -.1, "sends": {"0": .8}})["commit"]
    assert len(music.calls) == 6
    music.calls.clear()
    assert call("design_sound", commit=token)["verified_controls"] == 3
    assert [c for c, _ in music.calls] == [
        "get_session_info", "get_script_info", "get_track_info", "get_parameter_page", "get_parameter_page",
        "get_mixer_state", "set_device_patch", "set_device_patch", "set_track_mixer"]
    assert music.calls[5][1]["with_return_ids"] is True
    assert music.calls[6][1]["expected_values"] == [.625, .25]
    assert music.calls[7][1]["expected_values"] == [.25]
    mixer = music.calls[-1][1]
    assert mixer["expected_mixer"] == {"mute": True, "volume": .6, "panning": .25, "sends": {"0": .3}}
    assert mixer["expected_return_ids"] == {"0": music.inst._identity_for(music.song.return_tracks[0])}


@pytest.mark.parametrize("change,message", [
    ("knob", "Controls changed"), ("volume", "Mixer changed"), ("bus", "Return tracks changed")])
def test_final_tick_change_rejects_entire_control_or_mixer_batch(music, monkeypatch, change, message):
    if change == "knob":
        args = dict(patches=[[0, [["Mix", .75], ["Gain", .55]]]])
    else:
        args = dict(mix={"volume": .45, "mute": False, "sends": {"0": .8}})
    token = call("design_sound", track_index=0, **args)["commit"]
    exchange = live9._exchange
    track = music.track

    def intervene(name, params):
        if name == "set_device_patch":
            track.devices[0].parameters[0].value = .28
        if name == "set_track_mixer":
            if change == "volume":
                track.mixer_device.volume.value = .57
            else:
                music.song.return_tracks[0] = deepcopy(music.song.return_tracks[0])
        return exchange(name, params)

    monkeypatch.setattr(live9, "_exchange", intervene)
    assert message in call("design_sound", commit=token, error=True)
    assert track.devices[0].parameters[1].value == .625
    assert track.devices[0].parameters[0].value == (.28 if change == "knob" else .25)
    assert track.mute and track.mixer_device.sends[0].value == .3
    assert track.mixer_device.volume.value == (.57 if change == "volume" else .6)


def test_playback_started_during_commit_prevents_write(music, monkeypatch):
    exchange = live9._exchange

    def start(name, params):
        if name == "edit_structure":
            music.song.is_playing = True
        return exchange(name, params)

    monkeypatch.setattr(live9, "_exchange", start)
    key = call("create_instrument_track", name="Plan", instrument="instruments/Analog")["commit"]
    assert "playback" in call("create_instrument_track", commit=key, error=True)
    assert len(music.song.tracks) == 1


@pytest.mark.parametrize("state", ["record_mode", "session_record"])
def test_recording_blocks_without_consuming_token(music, state):
    token = call("design_sound", track_index=0, mix={"volume": .52})["commit"]
    setattr(music.song, state, True)
    assert "Stop playback" in call("design_sound", commit=token, error=True)
    assert not any(c == "set_track_mixer" for c, _ in music.calls)
    setattr(music.song, state, False)
    assert call("design_sound", commit=token)["mixed"]
