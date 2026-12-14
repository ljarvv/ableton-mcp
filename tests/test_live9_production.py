"""One simulated Set, real compact MCP calls and Remote Script handlers."""
from copy import deepcopy
from types import SimpleNamespace

from tests.test_compact_tools import call, host
from tests.test_composer import Slot
from tests.test_sound_tools import Envelope


class SessionSlot(Slot):
    def create_clip(self, length):
        super().create_clip(length)
        self.clip.has_envelopes = False
        self.clip.envelope = Envelope()

    def duplicate_clip_to(self, destination):
        assert not destination.has_clip
        destination.clip = deepcopy(self.clip)


def test_swung_odd_meter_kit_variation_and_echo_throw(host):
    """Build a 7/8 groove, soften only the last hats of a copy and automate its effect."""
    track = host.track
    track.has_midi_input, track.has_audio_input = True, False
    track.clip_slots = [SessionSlot(), SessionSlot()]
    chains = [SimpleNamespace(name=name) for name in ("Kick", "Hat")]
    pads = [SimpleNamespace(note=p, name=c.name, chains=[c]) for p, c in zip((52, 83), chains)]
    track.devices[0].class_name = "PingPongDelay"
    track.devices.insert(0, SimpleNamespace(name="Kit", class_name="DrumGroupDevice", parameters=[],
                                          can_have_drum_pads=True, drum_pads=pads, chains=chains))

    assert call("get_session_info")["meter"] == [7, 8]
    kit, echo = call("list_devices", track_index=0)["devices"]
    pitches = {name: note for note, name, *_ in call("drum_pads", track_index=0, device_path=kit[0])["pads"]}
    base = dict(track_index=0, clip_index=0)
    groove = dict(base, beats=3.5, swing=56, lanes={str(pitches["Kick"]): "X...x..", str(pitches["Hat"]): "xg"})
    preview = call("compose_pattern", **groove)
    assert not track.clip_slots[0].has_clip
    assert call("compose_pattern", **groove, commit=preview["commit"])["added"] == 18
    original = call("get_notes", **base)["notes"]
    variation = dict(track_index=0, clip_index=call("copy_clip", **base, destination_index=1)["clip_index"])
    change = dict(variation, pitches=[pitches["Hat"]], start=2., ops={"velocity": {"multiply": .5}})
    preview = call("transform_clip", **change)
    assert call("get_notes", **variation)["notes"] == original
    assert call("transform_clip", **change, commit=preview["commit"])["modified"] == 6
    edited = call("get_notes", **variation)["notes"]
    assert len(edited) == len(original)
    for before, after in zip(original, edited):
        if before[1] == 83 and before[2] >= 2.:
            assert after[:4] == before[:4] and after[4] < before[4]
        else:
            assert after == before

    param = call("get_device_parameters", track_index=0, device_path=echo[0], query="Mix")["parameters"][0]
    track.clip_slots[1].clip.automation_envelope = lambda p: track.clip_slots[1].clip.envelope
    target = dict(variation, device_path=echo[0], parameter_index=param[0])
    envelope = call("get_clip_automation", **target)
    assert envelope["parameter"] == "Mix"
    call("write_clip_automation", **target, edit_key=envelope["edit_key"], steps=[[3., .5, .75]])
    samples = call("get_clip_automation", **target, beats=[1., 3.25])["samples"]
    assert samples == [[1., .25], [3.25, .75]]
    assert not track.clip_slots[0].clip.envelope.steps
    assert call("mixer", track_index=0, mute=False, volume=.5)["volume"] == .5
    assert call("get_notes", **base)["notes"] == original
