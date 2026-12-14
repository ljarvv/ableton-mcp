"""Production calls through real MCP dispatch and the Remote Script on synthetic tracks."""
from copy import deepcopy
from types import SimpleNamespace

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from MCP_Server import live9
from MCP_Server.previews import PreviewCache
from tests.test_compact_tools import call, host
from tests.test_composer import Slot, Clip
from tests.test_sound_tools import Envelope


@pytest.fixture
def band(host):
    host.track.has_midi_input = True
    host.track.has_audio_input = False
    host.track.clip_slots = [Slot(), Slot()]
    second = deepcopy(host.track)
    second.name = "Lead"
    host.inst._song.tracks.append(second)
    host.inst._song.is_playing = False
    for track in host.inst._song.tracks:
        track.placed = []
        track.duplicate_clip_to_arrangement = lambda clip, beat, t=track: t.placed.append((clip, beat))
    host.other = second
    host.slot = host.track.clip_slots[0]
    return host


def _clip(track, rows=None):
    clip = track.clip_slots[0].clip = Clip()
    clip.rows = rows or [(60, 0., .25, 96, False), (62, .75, .25, 84, False)]
    clip.has_envelopes = False
    envelopes = {}
    clip.automation_envelope = lambda p: envelopes.setdefault(id(p), Envelope())
    return clip


SECTION = dict(parts=[{"track_index": 0, "name": "Drums", "lanes": {"36": "X...x..", "42": "xg"}},
                      {"track_index": 1, "notes": [[66, 0, 1/3, 86], [69, 1/3, 2., 81]]}],
               clip_index=0, beats=3.5)
WRITE = "write_arrangement_section"
AUTO = "automate_section"
HUMAN = "humanize_performance"
READ = "analyze_performance"
ENV = dict(track_index=0, clip_index=0, device_path=[0], parameter_index=1,
           steps=[[0., 2., .22], [2., .5, .57], [2.5, 1.5, .22]])


def test_multitrack_commit_verified_and_copied_only_after_writes(band):
    plan = call(WRITE, **SECTION, arrangement_beat=14, destination_confirmed=True)
    assert plan["parts"] == [[0, "Keys", 18], [1, "Lead", 2]]
    assert all(c.startswith("get_") for c, _ in band.calls)
    result = call(WRITE, commit=plan["commit"])
    assert result["verified_notes"] == 20 and result["copies_accepted"] == [0, 1]
    assert band.slot.clip.name == "Drums"
    assert band.track.placed == [(band.slot.clip, 14)]
    assert band.other.placed[0][0].rows[1][1] == 1/3
    writes = [(c, p) for c, p in band.calls if not c.startswith("get_")]
    assert [c for c, _ in writes] == [
        "create_clip", "add_notes_to_clip", "set_clip_name", "create_clip", "add_notes_to_clip",
        "duplicate_session_clip_to_arrangement", "duplicate_session_clip_to_arrangement"]
    for c, p in writes:
        assert p["set_id"] and p["target_id"] and p["slot_id"] and p["require_stopped"]
        if c != "create_clip":
            assert p["clip_id"] and p["revision"]
    assert "used" in call(WRITE, commit=plan["commit"], error=True)


@pytest.mark.parametrize("change", [
    {"beats": 0}, {"clip_index": -1}, {"arrangement_beat": 0}, {"parts": []},
    {"parts": [{"track_index": 0, "notes": [[60, 0, 1, True]]}]},
    {"parts": [{"track_index": 0, "notes": [[60, 3, 1, 77]]}]},
    {"parts": [{"track_index": 0, "notes": [[60, 3.5, 1e-10, 77]]}]},
    {"parts": [{"track_index": 0, "notes": [[60, 0, 1, 77], [60, .5, 2, 60]]}]},
    {"parts": [{"track_index": 0, "notes": [[60, 0, 1, 77]], "step": .5}]},
    {"parts": [{"track_index": 0, "lanes": {"36": "XX"}}, {"track_index": 0, "chords": [[65]]}]},
    {"parts": [{"track_index": True, "chords": [[65]]}]},
    {"parts": [{"track_index": 0, "chords": [[1.5]]}]},
    {"parts": [{"track_index": 0, "chords": [[65]], "gatte": .6}]},
])
def test_invalid_section_refused_locally(band, change):
    assert call(WRITE, **dict(SECTION, **change), error=True)
    assert not band.calls


def test_occupied_second_slot_and_incorrect_timeline_commit_never_touch_first(band):
    token = call(WRITE, **SECTION)["commit"]
    assert "changed" in call(WRITE, **SECTION, arrangement_beat=12, destination_confirmed=True,
                             commit=token, error=True)
    token = call(WRITE, **SECTION)["commit"]
    band.other.clip_slots[0].create_clip(3.5)
    assert "occupied" in call(WRITE, commit=token, error=True)
    assert not band.slot.has_clip and all(c.startswith("get_") for c, _ in band.calls)


def test_stale_slot_before_commit_rejects_entire_section(band):
    token = call(WRITE, **SECTION)["commit"]
    band.other.clip_slots[0] = Slot()
    assert "changed" in call(WRITE, commit=token, error=True)
    assert not band.slot.has_clip


def test_replaced_after_creation_is_not_written(band, monkeypatch):
    token = call(WRITE, **SECTION)["commit"]
    create = band.inst._create_clip

    def replace(*args):
        result = create(*args)
        band.slot.clip = Clip(result["length"])
        return result

    monkeypatch.setattr(band.inst, "_create_clip", replace)
    assert "identity changed" in call(WRITE, commit=token, error=True)
    assert not band.slot.clip.rows and not band.other.clip_slots[0].has_clip


def test_timeout_reports_partial_and_no_timeline_copy_or_automatic_retry(band, monkeypatch):
    token = call(WRITE, **SECTION, arrangement_beat=0, destination_confirmed=True)["commit"]
    exchange = live9._exchange
    attempts = []

    def timeout(c, p):
        if c == "add_notes_to_clip" and p["track_index"] == 1:
            attempts.append(c)
            raise TimeoutError("unknown outcome")
        return exchange(c, p)

    monkeypatch.setattr(live9, "_exchange", timeout)
    error = call(WRITE, commit=token, error=True)
    assert "unknown outcome" in error and '"completed":[0]' in error and "track 1" in error
    assert len(attempts) == 1 and not band.track.placed


def test_preview_cache_rejects_kind_change_eviction_expiry_and_large_input(monkeypatch):
    c = PreviewCache()
    key = c.issue("a", {"k": [1]}, {"target": "old"})
    assert c.take("a", key, {"k": None}) == ({"k": [1]}, {"target": "old"})
    key = c.issue("a", {}, {})
    with pytest.raises(ToolError):
        c.take("b", key, {})
    key = c.issue("a", {}, {})
    for _ in range(c.MAX_PLANS):
        c.issue("a", {}, {})
    with pytest.raises(ToolError):
        c.take("a", key, {})
    monkeypatch.setattr(c, "TTL", -1)
    key = c.issue("a", {}, {})
    with pytest.raises(ToolError):
        c.take("a", key, {})
    with pytest.raises(ToolError):
        c.issue("a", {"data": "x"*c.MAX_BYTES}, {})


def test_analysis_polyphony_rests_range_mute_and_multitrack(band):
    _clip(band.track, [(60, 0., 1., 92, False), (64, 0., .75, 98, False),
                       (60, 1., .125, 86, True), (67, 2., .25, 74, False)])
    _clip(band.other)
    r = call(READ, track_index=[0, 1], clip_index=0)
    assert r["columns"] == "track_index,notes,median_beats,under_half_beat,gaps,overlaps,velocity"
    assert r["tracks"][0] == [0, 3, .75, 1, 1, 1, [74, 98]]
    r = call(READ, track_index=0, clip_index=0, start=.25, pitches=[67])
    assert r["tracks"][0]["velocity"] == [74, 74]
    assert all(c.startswith("get_") for c, _ in band.calls)


@pytest.mark.parametrize("style", ["bass", "lead", "drums", "keys", "guitar"])
def test_humanize_is_deterministic_and_keeps_mutes_and_later_rests(band, style):
    source = [(60, 0., .125, 72, False), (64, 0., .125, 84, False), (67, .75, .25, 77, False),
              (65, 2., .5, 52, True), (60, 3.5, .25, 89, False)]
    _clip(band.track, source.copy())
    _clip(band.other, source.copy())
    for i, track in enumerate((band.track, band.other)):
        a = dict(track_index=i, clip_index=0, style=style, amount=1, seed=12, end=1)
        plan = call(HUMAN, **a)
        assert track.clip_slots[0].clip.rows == source
        assert call(HUMAN, **a, commit=plan["commit"])["verified"]
        result = track.clip_slots[0].clip.rows
        assert result[3:] == source[3:] and all(0 <= n[1] < 4 for n in result)
        if style == "drums":
            assert result[0][2] == result[1][2] == .125
        if style == "guitar":
            assert result[0][1] < result[1][1] and result[0][2] > .70
    assert band.slot.clip.rows == band.other.clip_slots[0].clip.rows


def test_humanize_checks_notes_changed_between_preview_and_commit(band):
    clip = _clip(band.track)
    token = call(HUMAN, track_index=0, clip_index=0, seed=8)["commit"]
    clip.rows.append((71, 3., .25, 80, False))
    assert "changed" in call(HUMAN, commit=token, error=True)
    assert not clip.replacements


def test_automation_batch_and_confirmed_timeline_copy(band):
    clip = _clip(band.track)
    _clip(band.other)
    env = [ENV, dict(ENV, track_index=1)]
    plan = call(AUTO, envelopes=env, arrangement_beat=32, destination_confirmed=True)
    assert plan["envelopes"][0][:4] == [0, 0, ENV["device_path"], ENV["parameter_index"]]
    assert plan["columns"] == "track,slot,device_path,param,name,steps"
    assert not clip.automation_envelope(band.track.devices[0].parameters[1]).steps
    result = call(AUTO, commit=plan["commit"])
    assert result["verified_midpoints"] == 6 and result["copies_accepted"] == [0, 1]
    assert band.track.placed == [(clip, 32)]


def test_automation_detects_moved_marker_note_or_curve(band):
    clip = _clip(band.track)
    for field in ("curve", "note", "length"):
        token = call(AUTO, envelopes=[ENV], overwrite=True)["commit"]
        if field == "curve":
            clip.automation_envelope(band.track.devices[0].parameters[1]).insert_step(0., 2., .8)
        elif field == "note":
            clip.rows.append((67, 2., .5, 99, False))
        else:
            clip.loop_end = 5.
        assert "changed" in call(AUTO, commit=token, error=True)
    assert all(c.startswith("get_") for c, _ in band.calls)


def test_automation_preflight_validates_every_destination(band):
    _clip(band.track)
    clip = _clip(band.other)
    clip.has_envelopes = True
    assert "overwrite" in call(AUTO, envelopes=[ENV, dict(ENV, track_index=1)], error=True)
    assert "outside" in call(AUTO, envelopes=[ENV, dict(ENV, track_index=1, steps=[[2, 1, 2]])],
                             overwrite=True, error=True)
    assert "overlapping" in call(AUTO, envelopes=[dict(ENV, steps=[[0, 2, .5], [1, 1, .8]])], error=True)
    assert all(c.startswith("get_") for c, _ in band.calls)


@pytest.mark.parametrize("attribute", ["is_playing", "session_record", "record_mode"])
def test_transport_started_after_preview_blocks_edits(band, attribute):
    token = call(WRITE, **SECTION)["commit"]
    assert all(c != "get_session_info" for c, _ in band.calls)
    setattr(band.inst._song, attribute, True)
    error = call(WRITE, commit=token, error=True)
    assert "Stop playback" in error and "not consumed" in error and "partial" not in error
    assert not band.slot.has_clip and not band.other.clip_slots[0].has_clip
    clip = _clip(band.track)
    for tool, args in [(HUMAN, dict(track_index=0, clip_index=0)), (AUTO, dict(envelopes=[ENV]))]:
        plan = call(tool, **args)
        assert "Stop playback" in call(tool, commit=plan["commit"], error=True)
    assert not clip.replacements and not clip.automation_envelope(band.track.devices[0].parameters[1]).steps
    assert all(c.startswith("get_") for c, _ in band.calls)
    setattr(band.inst._song, attribute, False)
    assert call(AUTO, commit=plan["commit"])["verified_midpoints"] == 3


def test_play_started_at_humanize_callback_reports_no_write(band, monkeypatch):
    clip = _clip(band.track)
    original = list(clip.rows)
    plan = call(HUMAN, track_index=0, clip_index=0, style="bass")
    exchange = live9._exchange

    def play(command, params):
        if command == "modify_notes":
            band.inst._song.is_playing = True
        return exchange(command, params)

    monkeypatch.setattr(live9, "_exchange", play)
    error = call(HUMAN, commit=plan["commit"], error=True)
    assert "No notes changed" in error and "partial" not in error
    assert clip.rows == original and not clip.replacements


def test_transport_guard_still_applies_after_preflight(band, monkeypatch):
    token = call(WRITE, **SECTION)["commit"]
    exchange = live9._exchange

    def play(c, p):
        if c == "create_clip" and p["track_index"] == 1:
            band.inst._song.is_playing = True
        return exchange(c, p)

    monkeypatch.setattr(live9, "_exchange", play)
    error = call(WRITE, commit=token, error=True)
    assert "Stop playback" in error and '"completed":[0]' in error
    assert band.slot.has_clip and not band.other.clip_slots[0].has_clip
    band.inst._song.is_playing = False
    assert "used" in call(WRITE, commit=token, error=True)


def test_automation_deepest_supported_rack_path(band):
    _clip(band.track)
    for _ in range(4):
        chain = SimpleNamespace(devices=band.track.devices)
        band.track.devices = [SimpleNamespace(can_have_chains=True, chains=[chain])]
    env = dict(ENV, device_path=[0]*9)
    key = call(AUTO, envelopes=[env])["commit"]
    assert call(AUTO, commit=key)["verified_midpoints"] == 3
    assert "path" in call(AUTO, envelopes=[dict(ENV, device_path=[0]*11)], error=True)


def test_mixer_send_refuses_replaced_return_even_if_parameter_unchanged(band):
    clip = _clip(band.track)
    control = band.track.mixer_device.sends[0]
    control.name = "A"
    returns = band.inst._song.return_tracks
    returns.append(SimpleNamespace(name="Reverb"))
    env = dict(ENV, device_path=[], parameter_index=2)
    key = call(AUTO, envelopes=[env])["commit"]
    returns[0] = SimpleNamespace(name="Delay")
    assert "changed" in call(AUTO, commit=key, error=True)
    assert not clip.automation_envelope(control).steps
    key = call(AUTO, envelopes=[env])["commit"]
    assert call(AUTO, commit=key)["verified_midpoints"] == 3
    writes = [p for c, p in band.calls if c == "write_clip_automation"]
    assert len(writes) == 1 and writes[0]["expected_return_id"] == band.inst._identity_for(returns[0])
    assert not any(c == "get_target_identity" and p.get("track_type") == "return" for c, p in band.calls)


def test_same_tick_send_destination_swap_cannot_write_a_curve(band, monkeypatch):
    clip = _clip(band.track)
    control = band.track.mixer_device.sends[0]
    control.name = "A"
    returns = band.inst._song.return_tracks
    returns.append(SimpleNamespace(name="Reverb", mixer_device=object()))
    env = dict(ENV, device_path=[], parameter_index=2)
    key = call(AUTO, envelopes=[env], arrangement_beat=4, destination_confirmed=True)["commit"]
    exchange = live9._exchange

    def swap(c, p):
        if c == "write_clip_automation":
            returns[0] = SimpleNamespace(name="Reverb", mixer_device=object())
        return exchange(c, p)

    monkeypatch.setattr(live9, "_exchange", swap)
    error = call(AUTO, commit=key, error=True)
    assert "changed" in error and '"completed":[]' in error
    assert not clip.automation_envelope(control).steps and not band.track.placed


def test_no_commit_for_unverifiable_send_destination(band, monkeypatch):
    _clip(band.track)
    band.track.mixer_device.sends[0].name = "A"
    band.inst._song.return_tracks.append(SimpleNamespace(name="Reverb"))
    exchange = live9._exchange

    def missing(c, p):
        result = exchange(c, p)
        if c == "get_clip_automation":
            result.pop("return_id", None)
        return result

    monkeypatch.setattr(live9, "_exchange", missing)
    env = dict(ENV, device_path=[], parameter_index=2)
    assert "Cannot verify send" in call(AUTO, envelopes=[env], error=True)
    assert all(c.startswith("get_") for c, _ in band.calls)


def test_frozen_track_and_disabled_control_abort_entire_section(band):
    token = call(WRITE, **SECTION)["commit"]
    band.other.is_frozen = True
    assert "Unfreeze" in call(WRITE, commit=token, error=True)
    assert not band.slot.has_clip
    band.other.is_frozen = False
    _clip(band.track)
    _clip(band.other)
    token = call(AUTO, envelopes=[ENV, dict(ENV, track_index=1)])["commit"]
    band.other.devices[0].parameters[1].is_enabled = False
    assert "disabled" in call(AUTO, commit=token, error=True)
    assert all(c.startswith("get_") for c, _ in band.calls)


@pytest.mark.parametrize("tool,args", [(HUMAN, dict(track_index=0, clip_index=0)), (AUTO, dict(envelopes=[ENV]))])
def test_same_count_and_notes_but_different_clip_aborts_before_edit(band, tool, args):
    first = _clip(band.track)
    token = call(tool, **args)["commit"]
    _clip(band.track, first.rows.copy())
    assert "changed" in call(tool, commit=token, error=True)
    assert all(c.startswith("get_") for c, _ in band.calls)


@pytest.mark.parametrize("phase", ["write_clip_automation", "duplicate_session_clip_to_arrangement"])
def test_late_second_target_change_reports_partial_without_retry(band, monkeypatch, phase):
    _clip(band.track)
    other = _clip(band.other)
    token = call(AUTO, envelopes=[ENV, dict(ENV, track_index=1)], arrangement_beat=4,
                 destination_confirmed=True)["commit"]
    exchange = live9._exchange

    def change(c, p):
        if c == phase and p["track_index"] == 1:
            if phase == "write_clip_automation":
                _clip(band.other, other.rows.copy())
            else:
                other.loop_end = 4.5
        return exchange(c, p)

    monkeypatch.setattr(live9, "_exchange", change)
    error = call(AUTO, commit=token, error=True)
    assert "changed" in error and not band.other.placed
    assert sum(c == phase for c, _ in band.calls) == 2
    if phase == "write_clip_automation":
        assert '"completed":[0]' in error and not band.track.placed
        assert not other.automation_envelope(band.other.devices[0].parameters[1]).steps
    else:
        assert '"completed":[0,1]' in error and '"copies_accepted":[0]' in error


def test_second_curve_needs_consent_and_shared_source_is_only_copied_once(band):
    clip = _clip(band.track)
    envs = [ENV, dict(ENV, parameter_index=0)]
    assert "overwrite" in call(AUTO, envelopes=envs, error=True)
    assert "Combine" in call(AUTO, envelopes=[ENV, ENV], overwrite=True, error=True)
    token = call(AUTO, envelopes=envs, overwrite=True, arrangement_beat=8, destination_confirmed=True)["commit"]
    assert call(AUTO, commit=token)["copies_accepted"] == [0]
    assert band.track.placed == [(clip, 8)]
    writes = [(c, p) for c, p in band.calls if not c.startswith("get_")]
    assert len(writes) == 3
    for c, p in writes:
        assert p["require_stopped"] and p["expected_beats"] == [0, 4]
        assert all(p[k] for k in ("set_id", "target_id", "clip_id", "slot_id", "revision"))
        if c == "write_clip_automation":
            assert p["parameter_id"] and p["expected_samples"] and p["overwrite"]


def test_humanize_fixed_muted_neighbors_and_zero_amount(band):
    source = [(60, 0., .5, 75, True), (60, .5, .125, 84, False), (60, .75, .125, 64, True),
              (64, 1., .5, 90, False)]
    clip = _clip(band.track, source.copy())
    a = dict(track_index=0, clip_index=0, style="guitar", seed=1)
    assert "commit" not in call(HUMAN, **a, amount=0)
    token = call(HUMAN, **a, amount=1)["commit"]
    assert call(HUMAN, commit=token)["verified"]
    assert clip.rows[0] == source[0] and clip.rows[2] == source[2]
    assert clip.rows[1][1] == .5 and clip.rows[1][2] == .25


def test_large_clip_stops_after_first_page(band):
    c = _clip(band.track, [(60, float(i), .25, 96, False) for i in range(4097)])
    c.length = c.loop_end = 4100.
    for tool in (READ, HUMAN):
        assert "4096" in call(tool, track_index=0, clip_index=0, error=True)
    assert sum(c == "get_notes" for c, _ in band.calls) == 2
    assert all(c.startswith("get_") for c, _ in band.calls)


def test_old_surface_can_preview_and_analyze_but_has_no_edit_token(band, monkeypatch):
    exchange = live9._exchange
    for track in band.inst._song.tracks:
        track.devices[0].class_name = "Echo"

    def old(c, p):
        reply = exchange(c, p)
        if c == "get_script_info":
            reply.pop("set_id", None)
            reply.pop("guarded_controls", None)
        if c == "get_target_identity":
            reply.pop("is_midi_track", None)
        if c == "get_clip_automation":
            reply.pop("return_id", None)
        return reply

    monkeypatch.setattr(live9, "_exchange", old)
    plans = [call(WRITE, **SECTION)]
    _clip(band.track).name = "Keys"
    plans.extend([call(HUMAN, track_index=0, clip_index=0), call(AUTO, envelopes=[ENV])])
    band.track.mixer_device.sends[0].name = "A"
    band.inst._song.return_tracks.append(SimpleNamespace(name="Reverb"))
    plans.append(call(AUTO, envelopes=[dict(ENV, device_path=[], parameter_index=2)]))
    assert all("commit" not in p and "Preview only" in p["warning"] for p in plans)
    assert call(READ, track_index=0, clip_index=0)["tracks"][0]["notes"] == 2
    assert all(c.startswith("get_") for c, _ in band.calls)
