# -*- coding: utf-8 -*-
"""Run with python2.7 -B tests/py27_bridge_smoke.py. No pytest or Live needed.

This uses the real script and loopback sockets with a tiny fake Live Set.
An ephemeral port keeps it independent of an already running Live bridge.
"""
from __future__ import print_function, unicode_literals

import json
import os
import select
import socket
import sys
import threading
import time
import types


MAIN = threading.current_thread().ident


def on_main_thread(*args):
    assert threading.current_thread().ident == MAIN, "Live called from a worker"


class Clip(object):
    name = "Étude"
    length = 4.0
    is_playing = False
    is_midi_clip = True
    notes = ()

    def set_notes(self, rows):
        on_main_thread()
        assert isinstance(rows, tuple) and all(len(row) == 5 for row in rows)
        self.notes += rows

    def get_notes(self, start, pitch, length, count):
        on_main_thread()
        assert (start, pitch, length, count) == (0.0, 0, self.length, 128)
        return self.notes


class Slot(object):
    has_clip = True
    clip = Clip()


class Mixer(object):
    sends = []

    def __init__(self):
        self.volume = self.panning = self
        self.value = .7


class Track(object):
    name = "MIDI"
    clip_slots = [Slot()]
    devices = []
    has_audio_input = mute = solo = False
    has_midi_input = True
    mixer_device = Mixer()


class Song(object):
    tracks = [Track()]
    master_track = Track()
    return_tracks = scenes = cue_points = []
    tempo = 120.
    signature_numerator = signature_denominator = 4
    begin_undo_step = end_undo_step = on_main_thread


class ControlSurface(object):
    __init__ = log_message = show_message = update_display = disconnect = on_main_thread

    def song(self):
        on_main_thread()
        return Song()

    def application(self):
        on_main_thread()
        return self


def command(command_type, **params):
    data = json.dumps({"type": command_type, "params": params}, ensure_ascii=False)
    return data.encode("utf-8") + b"\n"


def receive(surface, client, count):
    # Simulate the host's display callback while the real worker serves TCP.
    deadline = time.time() + 5
    decoder = json.JSONDecoder()
    buffer = b""
    replies = []
    while len(replies) < count:
        assert time.time() < deadline, "Timed out after %d replies" % len(replies)
        surface.update_display()
        if not select.select([client], [], [], 0.01)[0]:
            continue
        data = client.recv(4096)
        assert data, "Unexpected disconnect"
        buffer += data
        while buffer.strip():
            try:
                text = buffer.decode("utf-8").lstrip()
                reply, end = decoder.raw_decode(text)
            except ValueError:
                break
            assert reply["status"] == "success", reply
            replies.append(reply["result"])
            buffer = text[end:].encode("utf-8")
    assert len(replies) == count
    return replies


def exchange(surface, client, command_type, **params):
    request = {"type": command_type, "params": params, "response_frame": "lf"}
    client.sendall(json.dumps(request).encode("utf-8") + b"\n")
    data = b""
    deadline = time.time() + 3
    while not data.endswith(b"\n"):
        assert time.time() < deadline
        surface.update_display()
        if select.select([client], [], [], .01)[0]:
            chunk = client.recv(8192)
            assert chunk, "Unexpected disconnect"
            data += chunk
    return json.loads(data.decode("utf-8"))


def main():
    sys.modules["_Framework"] = types.ModuleType(str("_Framework"))
    module = types.ModuleType(str("_Framework.ControlSurface"))
    module.ControlSurface = ControlSurface
    sys.modules[module.__name__] = module
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    import AbletonMCP_Remote_Script as bridge

    bridge.HOST, bridge.DEFAULT_PORT = "127.0.0.1", 0
    # Keep the fake host independent of any local safety.json or event listeners.
    bridge.load_safety_config = lambda: bridge.validate_safety_config({})
    os.environ.pop("ABLETON_MCP_PASSIVE_LISTENERS", None)
    # Reproduce Set replacement while the previous exclusive listener is
    # still bound. Pump display callbacks exactly as Live would.
    prior = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    prior.bind((bridge.HOST, 0))
    prior.listen(1)
    bridge.DEFAULT_PORT = prior.getsockname()[1]
    surface = bridge.create_instance(None)
    assert not surface.running and surface._listen_after is not None
    prior.close()
    client = None
    try:
        deadline = time.time() + 3
        while not surface.running and time.time() < deadline:
            surface.update_display()
            time.sleep(.01)
        assert surface.running
        client = socket.create_connection(surface.server.getsockname(), timeout=2)
        name = "Café 音"
        request = command("set_track_name", name=name)
        split = request.index("é".encode("utf-8")) + 1
        client.sendall(request[:split])
        assert not select.select([client], [], [], 0.1)[0], "Partial UTF-8 frame received a reply"
        client.sendall(request[split:] + command("get_target_identity")
                       + command("add_notes_to_clip", notes=[{"pitch": 60}, {"pitch": 67, "start_time": 0.5}])
                       + command("get_clip_notes") + command("get_script_info"))
        edit, read, write, clip, info = receive(surface, client, 5)
        assert edit["name"] == read["name"] == name
        assert write["api_used"] == "set_notes" and clip["clip_name"] == "Étude"
        assert write["verified"] and write["revision"]
        assert [row["pitch"] for row in clip["notes"]] == [60, 67]
        assert info["python"] == sys.version.split()[0]
        assert info["set_id"] and info["response_frame"] == "lf"
        # Guarded edits and strict snapshots use the negotiated framing for
        # both successful and failed replies on the same connection.
        guarded = dict(set_id=info["set_id"], target_id=read["target_id"], require_stopped=True)
        edit = exchange(surface, client, "set_track_name", name="音 Étude", **guarded)
        assert edit["result"]["name"] == "音 Étude"
        stale = exchange(surface, client, "set_track_name", name="stale", **dict(guarded, set_id="old"))
        assert stale["error"]["code"] == "stale_set"
        empty = exchange(surface, client, "set_track_name", name="empty", **dict(guarded, target_id=None))
        assert empty["error"]["code"] == "identity_required"
        snap = exchange(surface, client, "get_session_snapshot", strict=True, set_id=info["set_id"])
        assert snap["result"]["tracks"][0]["name"] == "音 Étude"
        assert snap["result"]["tracks"][0]["clip_slots"][0]["clip"]["note_count"] == 2

        def read_error(*args):
            on_main_thread()
            raise RuntimeError("Erreur Café 音")
        surface._song.tracks[0].clip_slots[0].clip.get_notes = read_error
        failed = exchange(surface, client, "get_session_snapshot", strict=True, set_id=info["set_id"])
        assert failed["error"]["code"] == "checkpoint_failed" and "Erreur Café 音" in failed["message"], failed
        assert exchange(surface, client, "get_target_identity")["result"]["name"] == "音 Étude"
    finally:
        surface.disconnect()
        if client is not None:
            try:
                assert client.recv(1) == b"", "Disconnect did not close the active client"
            finally:
                client.close()
    print("PASS Python %s: port recovery, loopback, UTF-8, 11 requests, guards, LF errors, verified MIDI, strict checkpoint, shutdown (stub Live)" %
          sys.version.split()[0])


if __name__ == "__main__":
    main()
