"""Exercise compact sound tools via MCP and the real dispatcher on fake Live objects."""
from types import SimpleNamespace as Obj

import pytest

from MCP_Server import live9
from tests.test_compact_tools import call
from tests.test_integrated_mixer import Param
from tests.test_remote_script_bridge import _load_script_module, make_instance


class Envelope:
    def __init__(self):
        self.steps = []

    def value_at_time(self, beat):
        for start, length, value in reversed(self.steps):
            if start <= beat < start + length:
                return value
        return 0.25

    def insert_step(self, *args):
        self.steps.append(args)


@pytest.fixture
def host(monkeypatch, tmp_path):
    safety = tmp_path / "safety.json"
    safety.write_text("{}")
    monkeypatch.setenv("ABLETON_MCP_SAFETY_CONFIG", str(safety))
    rs = _load_script_module()
    inst = make_instance(rs)
    gain, mode = Param(.25), Param(1, 0, 2)
    gain.name, gain.original_name = "Drive", "Input Gain"
    mode.name, mode.is_quantized, mode.value_items = "Mode", True, ["A", "B", "C"]
    dev = Obj(name="Écho", class_name="PluginDevice", parameters=[gain, mode],
              presets=["Init", "Düsseldorf", "Dust"], selected_preset_index=0)
    chain = Obj(name="FX", devices=[dev], mute=False, solo=False,
                mixer_device=Obj(volume=Param(.8), panning=Param(0, -1, 1)))
    rack = Obj(name="Rack", class_name="AudioEffectGroupDevice", parameters=[], can_have_chains=True, chains=[chain])
    env = Envelope()
    clip = Obj(name="Break", loop_start=1., loop_end=5., has_envelopes=False, automation_envelope=lambda p: env)
    track = Obj(name="Drums", devices=[rack], clip_slots=[Obj(has_clip=True, clip=clip)])
    inst._song = Obj(tracks=[track], return_tracks=[track], master_track=track)

    def exchange(name, params):
        reply = inst._execute_command({"type": name, "params": params})
        if isinstance(reply, rs.DeferredOperation):
            op = reply
            try:
                while True:
                    result = op.poll()
                    if result is not rs._WAIT_FOR_TICK:
                        op.close()
                        return result
            except rs.CommandFailure as error:
                op.close(failed=True)
                reply = inst._command_error_response(name, error)
        if reply["status"] == "error":
            raise live9.AbletonCommandError(reply["message"], reply["error"])
        return reply["result"]

    monkeypatch.setattr(live9, "_exchange", exchange)

    def on_track(tool, **args):
        return call(tool, track_index=0, **args)

    target = dict(device_path=[0, 0, 0])
    page = on_track("get_device_parameters", **target)
    return Obj(call=on_track, inst=inst, gain=gain, mode=mode, dev=dev, env=env, clip=clip, track=track, chain=chain,
               safety=safety, target=target, patch=dict(target, edit_key=page["edit_key"]),
               automation=dict(target, clip_index=0, parameter_index=0))


def test_nested_pages_return_only_direct_children(host):
    racks = host.call("list_devices", track_type="master")
    assert racks["devices"] == [[[0], "Rack", "AudioEffectGroupDevice", 0, 1]]
    chains = host.call("list_devices", path=[0], track_type="return")
    assert chains["chains"] == [[[0, 0], "FX", 1, False, False]]
    assert host.call("list_devices", path=[0, 0])["devices"] == [[[0, 0, 0], "Écho", "PluginDevice", 2, 0]]
    assert "chain_index" in host.call("list_devices", path=[0, 1], error=True)


def test_parameter_query_keeps_live_indices_and_caps_scans(host):
    def read(**args):
        return host.call("get_device_parameters", **host.target, **args)
    assert read(query="INPUT")["parameters"][0][1] == "Drive"
    host.dev.parameters = [host.gain] * 129 + [host.mode]
    page = read(query="mode", limit=1)
    assert page["parameters"] == [] and page["next_offset"] == 128
    page = read(query="mode", limit=1, offset=128)
    assert page["choices"] == ["A", "B", "C"] and page["parameters"][0][0] == 129
    assert "next_offset" not in page


def test_rack_chain_guarded_mix_and_zero_values(host):
    target = dict(path=[0, 0], track_type="return")
    read = host.call("rack_chain", **target)
    assert read["volume"] == .8 and not read["mute"]
    assert "edit_key" in host.call("rack_chain", **target, volume=0, error=True)
    mix = host.call("rack_chain", **target, edit_key=read["edit_key"], mute=True, solo=False, volume=0, panning=-.5)
    assert mix["volume"] == 0 and mix["panning"] == -.5 and mix["mute"] and not mix["solo"]
    assert "edit_key" not in mix and host.chain.mixer_device.volume.value == 0
    host.track.devices[0].chains[0] = Obj(name="Replaced")
    assert "stale_target" in host.call("rack_chain", **target, edit_key=read["edit_key"], solo=True, error=True)


def test_chain_mix_preflights_automation_and_recording(host):
    target = dict(path=[0, 0])
    target["edit_key"] = host.call("rack_chain", **target)["edit_key"]
    host.chain.mixer_device.volume.automation_state = 1
    assert "automation" in host.call("rack_chain", **target, mute=True, volume=.3, error=True)
    host.clip.is_recording = True
    host.track.playing_slot_index = 0
    assert "recording" in host.call("rack_chain", **target, mute=True, error=True)
    assert not host.chain.mute


def test_batch_patch_is_one_checked_operation(host):
    result = host.call("set_device_patch", **host.patch, changes=[[0, "Drive", .375], [1, "Mode", 2]])
    assert result["verified"] == 2 and host.gain.value == .375 and host.mode.value == 2
    host.patch["edit_key"][1] = "stale"
    assert "stale" in host.call("set_device_patch", **host.patch, changes=[[0, "Drive", .25]], error=True)
    assert host.gain.value == .375


@pytest.mark.parametrize("bad", [[0, "Drive", 1], [1, "Mode", 1.1], [1, "Mode", 3], [1, "Other", 2], [1, "Mode", True]])
def test_patch_late_errors_prevent_earlier_writes(host, bad):
    host.call("set_device_patch", **host.patch, changes=[[0, "Drive", .5], bad], error=True)
    assert host.gain.value == .25 and host.mode.value == 1


def test_failed_parameter_write_rolls_back_and_verifies(host):
    class Clamped(Param):
        @property
        def value(self):
            return self._value

        @value.setter
        def value(self, value):
            self._value = min(1, value)

    host.dev.parameters[1] = Clamped(1, 0, 2)
    host.dev.parameters[1].name = "Limit"
    error = host.call("set_device_patch", **host.patch, changes=[[0, "Drive", .5], [1, "Limit", 2]], error=True)
    assert '"rollback_complete":true' in error and host.gain.value == .25


def test_automation_disabled_and_recording_block_patch(host):
    def blocked(reason):
        error = host.call("set_device_patch", **host.patch, changes=[[0, "Drive", .5]], error=True)
        assert reason in error and host.gain.value == .25
    host.gain.automation_state = 1
    blocked("automation")
    host.gain.automation_state, host.gain.is_enabled = 0, False
    blocked("disabled")
    host.gain.is_enabled, host.inst._song.session_record = True, True
    blocked("recording")


def test_preset_discovery_confirmation_and_stale_guard(host):
    read = host.call("plugin_presets", **host.target, query="D", limit=1)
    assert read["presets"] == [[1, "Düsseldorf"]] and read["next_offset"] == 2
    edit = dict(host.target, edit_key=read["edit_key"], preset_index=1, preset_name="Düsseldorf")
    assert "replace_patch" in host.call("select_plugin_preset", **edit, error=True)
    assert host.dev.selected_preset_index == 0
    edit["replace_patch"] = True
    selected = host.call("select_plugin_preset", **edit)
    assert selected["selected"] == 1 and selected["verified"] is True
    assert "stale" in host.call("select_plugin_preset", **edit, error=True)
    del host.dev.presets
    assert "unsupported" in host.call("plugin_presets", **host.target, error=True)


def test_filtered_program_round_trip_from_nonzero_index(host):
    host.dev.selected_preset_index = 2
    page = host.call("plugin_presets", **host.target, query="Düss", limit=1)
    assert page["presets"] == [[1, "Düsseldorf"]] and page["selected_name"] == "Dust"
    assert page["selected"] == 2 and page["next_offset"] == 2
    changed = host.call("select_plugin_preset", **host.target, edit_key=page["edit_key"],
                        preset_index=1, preset_name="Düsseldorf", replace_patch=True)
    assert changed["edit_key"] == [*page["edit_key"][:2], 1]
    restored = host.call("select_plugin_preset", **host.target, edit_key=changed["edit_key"],
                         preset_index=page["selected"], preset_name=page["selected_name"], replace_patch=True)
    assert restored["verified"] and host.dev.selected_preset_index == 2
    assert restored["edit_key"] == page["edit_key"]


def test_off_page_program_lookup_is_bounded(host, monkeypatch):
    exchange = live9._exchange
    reads = []

    def capture(command, params):
        if command == "get_plugin_presets":
            reads.append(params)
        return exchange(command, params)

    monkeypatch.setattr(live9, "_exchange", capture)
    host.dev.selected_preset_index = 2
    host.dev.presets[2] = ""
    first = host.call("plugin_presets", **host.target, limit=1)
    assert first["selected_name"] == "" and first["presets"] == [[0, "Init"]]
    assert len(reads) == 2 and reads[1]["offset"] == 2 and reads[1]["limit"] == 1
    assert [reads[1]["target_id"], reads[1]["device_id"]] == first["edit_key"][:2]
    for options in (dict(offset=1, limit=1), dict(limit=3)):
        reads.clear()
        page = host.call("plugin_presets", **host.target, **options)
        assert len(reads) == 1 and "selected_name" not in page


def test_changed_selection_during_filtered_search_returns_no_key(host, monkeypatch):
    exchange = live9._exchange

    def change(command, params):
        if command == "get_plugin_presets" and "device_id" in params:
            host.dev.selected_preset_index = 2
        return exchange(command, params)

    monkeypatch.setattr(live9, "_exchange", change)
    message = host.call("plugin_presets", **host.target, query="Düss", error=True)
    assert "changed during search" in message and "edit_key" not in message


def test_only_exposed_program_is_not_an_alternative(host):
    host.dev.presets = [""]
    for query in ("", "nothing"):
        result = host.call("plugin_presets", **host.target, query=query)
        assert result["count"] == 1 and result["switchable"] is False
        assert "edit_key" not in result
    host.dev.presets = ["", "", "Room"]
    result = host.call("plugin_presets", **host.target, query="Room", limit=1)
    assert result["presets"] == [[2, "Room"]] and result["count"] == 3
    edit = dict(host.target, edit_key=result["edit_key"], preset_index=1, preset_name="", replace_patch=True)
    assert host.call("select_plugin_preset", **edit)["verified"] is True
    edit["edit_key"] = host.call("plugin_presets", **host.target)["edit_key"]
    same = host.call("select_plugin_preset", **edit)
    assert same["changed"] is False and "Already selected" in same["reason"]


@pytest.mark.parametrize("fault", ["device", "name", "selection", "timeout"])
def test_program_confirmation_does_not_replay_or_trust_mismatched_readback(host, monkeypatch, fault):
    read = host.call("plugin_presets", **host.target)
    exchange = live9._exchange
    calls = []

    def intercept(command, params):
        calls.append(command)
        if command == "get_plugin_presets":
            assert params["offset"] == params["limit"] == 1
            if fault == "timeout":
                raise TimeoutError("program read timed out")
        result = exchange(command, params)
        if command == "get_plugin_presets":
            if fault == "name":
                result["presets"][0][1] = "Unexpected"
            elif fault == "selection":
                result["selected"] = 0
            else:
                result["edit_key"][1] = "different device"
        return result

    monkeypatch.setattr(live9, "_exchange", intercept)
    error = host.call("select_plugin_preset", **host.target, edit_key=read["edit_key"], preset_index=1,
                      preset_name="Düsseldorf", replace_patch=True, error=True)
    assert "readback" in error and "before retrying" in error
    assert calls == ["set_plugin_preset", "get_plugin_presets"]
    assert host.dev.selected_preset_index == 1


def test_on_off_only_hint_does_not_mistake_a_filtered_page_for_a_device(host):
    host.gain.name = "Device On"
    for brief in (True, False):
        host.dev.parameters = [host.gain, host.mode]
        assert "hint" not in host.call("get_device_parameters", **host.target, brief=brief, limit=1)
        host.dev.parameters = [host.gain]
        assert "Configure" in host.call("get_device_parameters", **host.target, brief=brief)["hint"]


def test_automation_roundtrip_midpoints_and_partial_failures(host):
    read = host.call("get_clip_automation", **host.automation)
    assert read["samples"] == [[1, .25]] and not host.env.steps
    edit = dict(host.automation, edit_key=read["edit_key"], steps=[[1, .5, .125], [1.5, .25, .625]])
    assert host.call("write_clip_automation", **edit)["verified_midpoints"] == 2
    assert host.call("get_clip_automation", **host.automation, beats=[1.25, 1.625])["samples"] == [[1.25, .125], [1.625, .625]]

    def partial(*step):
        if len(host.env.steps) == 3:
            raise RuntimeError("rejected")
        host.env.steps.append(step)
    host.env.insert_step = partial
    error = host.call("write_clip_automation", **edit, error=True)
    assert "automation_uncertain" in error and '"inserts_completed":1' in error and len(host.env.steps) == 3


@pytest.mark.parametrize("bad", [[1.125, 1, .4], [4.75, .5, .4], [2, 0, .2], [2, 1, 1.01]])
def test_automation_preflights_every_step(host, bad):
    read = host.call("get_clip_automation", **host.automation)
    host.call("write_clip_automation", **host.automation, edit_key=read["edit_key"], steps=[[1, .25, .2], bad], error=True)
    assert not host.env.steps


def test_envelope_guards_no_implicit_override_or_recording(host):
    host.clip.has_envelopes = True
    read = host.call("get_clip_automation", **host.automation)
    edit = dict(host.automation, edit_key=read["edit_key"], steps=[[1, 1, .5]])
    assert read["overwrite_required"]
    assert "overwrite" in host.call("write_clip_automation", **edit, error=True)
    edit["overwrite"] = True
    host.gain.automation_state = 2
    assert "overridden" in host.call("write_clip_automation", **edit, error=True)
    host.gain.automation_state, host.clip.is_recording = 1, True
    assert "recording" in host.call("write_clip_automation", **edit, error=True)
    host.clip.is_recording = False
    assert not host.env.steps
    assert host.call("write_clip_automation", **edit)["verified_midpoints"] == 1


def test_missing_envelope_and_read_only_policy_are_safe(host):
    key = host.call("get_clip_automation", **host.automation)["edit_key"]
    edit = dict(host.automation, edit_key=key, steps=[[1, 1, .5]])
    host.clip.automation_envelope = lambda param: None
    assert "unsupported" in host.call("write_clip_automation", **edit, error=True)
    host.safety.write_text('{"read_only":true}')
    assert "safety_refused" in host.call("write_clip_automation", **edit, error=True)
    assert "safety_refused" in host.call("set_device_patch", **host.patch, changes=[[0, "Drive", .9]], error=True)
    assert host.call("plugin_presets", **host.target)["selected"] == 0
    assert not host.env.steps and host.gain.value == .25


def test_replaced_clip_fails_before_insert(host):
    key = host.call("get_clip_automation", **host.automation)["edit_key"]
    host.track.clip_slots[0].clip = Obj(name="Other")
    error = host.call("write_clip_automation", **host.automation, edit_key=key, steps=[[1, 1, .5]], error=True)
    assert "stale_target" in error and not host.env.steps


def test_midpoint_mismatch_reports_unknown_without_retry(host):
    key = host.call("get_clip_automation", **host.automation)["edit_key"]
    host.env.value_at_time = lambda beat: 0
    error = host.call("write_clip_automation", **host.automation, edit_key=key, steps=[[1, 1, .5]], error=True)
    assert "midpoint" in error and "automation_uncertain" in error and len(host.env.steps) == 1


def test_unwarped_audio_requires_beats(host):
    host.clip.is_audio_clip, host.clip.warping = True, False
    assert "warped" in host.call("get_clip_automation", **host.automation, error=True)
    host.clip.warping = True
    assert host.call("get_clip_automation", **host.automation)["beats"] == [1, 5]


@pytest.fixture
def mixer(host):
    controls = [Param(.6), Param(0, -1, 1), Param(.25), Param(.2)]
    envelopes = {}
    for control, name in zip(controls, ("Volume", "Pan", "A-Reverb", "B-Delay")):
        control.name = name
        envelopes[control] = Envelope()
    host.track.mixer_device = Obj(volume=controls[0], panning=controls[1], sends=controls[2:])
    host.inst._song.return_tracks = [Obj(name="Reverb"), Obj(name="Delay")]
    host.clip.automation_envelope = envelopes.get
    return controls, envelopes


def test_envelope_refuses_return_swap_even_when_send_control_is_unchanged(host, mixer):
    target = dict(device_path=[], clip_index=0, parameter_index=2)
    read = host.call("get_clip_automation", **target)
    assert len(read["edit_key"]) == 5
    host.inst._song.return_tracks.reverse()
    error = host.call("write_clip_automation", **target, edit_key=read["edit_key"],
                      steps=[[1, .25, .25]], error=True)
    assert "stale_target" in error
    assert not any(e.steps for e in mixer[1].values())


@pytest.mark.parametrize("index,value", [(0, .25), (1, -.5), (2, .75), (3, .125)])
def test_clip_mixer_envelope_targets_one_control_and_leaves_knobs_alone(host, mixer, index, value):
    controls, envelopes = mixer
    target = dict(device_path=[], clip_index=0, parameter_index=index)
    read = host.call("get_clip_automation", **target)
    assert read["parameter"] == controls[index].name
    edit = dict(target, edit_key=read["edit_key"], steps=[[1, .25, value]])
    assert host.call("write_clip_automation", **edit)["verified_midpoints"] == 1
    assert host.call("get_clip_automation", **target, beats=[1.125])["samples"] == [[1.125, value]]
    assert [p for p in controls if envelopes[p].steps] == [controls[index]]
    assert [p.value for p in controls] == [.6, 0, .25, .2]


def test_mixer_envelope_rejects_missing_or_reordered_sends_and_unapproved_overwrite(host, mixer):
    controls, envelopes = mixer
    target = dict(device_path=[], clip_index=0, parameter_index=2)
    controls[2].automation_state = 1
    read = host.call("get_clip_automation", **target)
    edit = dict(target, edit_key=read["edit_key"], steps=[[1, .25, .5]])
    assert "overwrite" in host.call("write_clip_automation", **edit, error=True)
    host.track.mixer_device.sends.reverse()
    assert "stale_target" in host.call("write_clip_automation", **edit, overwrite=True, error=True)
    host.track.mixer_device.sends.clear()
    assert "parameter_index" in host.call("get_clip_automation", **target, error=True)
    assert not any(e.steps for e in envelopes.values())
