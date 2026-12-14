# -*- coding: utf-8 -*-
from __future__ import absolute_import, print_function, unicode_literals

from _Framework.ControlSurface import ControlSurface
import os
import errno
import sys
import uuid
import re
import math
import select
import socket
import json
import threading
import time
import traceback

# Live 9 decodes JSON strings as unicode, including the command name.
try:
    text_type = unicode
    string_types = (basestring,)
except NameError:
    text_type = str
    string_types = (str,)


def _fullmatch(pattern, text, flags=0):
    return re.match("(?:" + pattern + r")\Z", text, flags)


def error_text(error):
    try:
        return text_type(error)
    except UnicodeError:
        return repr(error).decode("utf-8", "replace") if sys.version_info[0] == 2 else repr(error)



try:
    import Queue as queue  # Python 2
except ImportError:
    import queue  # Python 3

# Constants for socket communication
DEFAULT_PORT = 9877
# Loopback, not 0.0.0.0. This socket takes unauthenticated commands that import
# arbitrary absolute paths, load browser items and drive the transport, so
# anything that can reach the port controls the DAW. Binding every interface
# exposed that to the whole local network — and to any network the machine is
# routable from.
#
# Running Live and the MCP server on different machines is the one legitimate
# reason to widen this; set ABLETON_MCP_HOST to do so deliberately, and put it
# behind a trusted network or an explicit relay.
HOST = os.environ.get("ABLETON_MCP_HOST", "127.0.0.1")

# A command that never completes must not grow the buffer without bound.
# Generous enough for a large add_notes_to_clip payload.
MAX_REQUEST_BYTES = 16 * 1024 * 1024

EXPECTED_COMMAND_ERRORS = (ValueError, IndexError)

# Bumped whenever the TCP command surface changes; the MCP server compares
# this to EXPECTED_REMOTE_SCRIPT_VERSION.
SCRIPT_VERSION = "1.11.0-live9"
PROTOCOL_VERSION = 1

SCRIPT_CAPABILITIES = [
    "get_locators",
    "get_target_identity",
    "get_script_info",
    "get_session_info",
    "get_track_info",
    "create_midi_track",
    "create_audio_track",
    "set_track_name",
    "create_clip",
    "create_audio_clip",
    "add_notes_to_clip",
    "clear_notes_from_clip",
    "set_clip_name",
    "set_arrangement_clip_name",
    "set_tempo",
    "fire_clip",
    "stop_clip",
    "delete_clip",
    "start_playback",
    "stop_playback",
    "load_instrument_or_effect",
    "load_browser_item",
    "switch_to_arrangement_view",
    "set_current_song_time",
    "duplicate_session_clip_to_arrangement",
    "map_rack_magnitude",
    "inspect_rack",
    "create_locator",
    "get_browser_item",
    "get_browser_categories",
    "get_browser_items",
    "get_browser_tree",
    "get_browser_items_at_path",
    "get_arrangement_clips",
    "get_clip_notes",
    "get_device_parameters",
    "get_session_snapshot",
    "drain_passive_events",
    "set_device_parameter",
]

ROUTING_FIELDS = (("input_type", "input_routing_type"), ("input_channel", "input_routing_channel"),
                  ("output_type", "output_routing_type"), ("output_channel", "output_routing_channel"))

INTEGRATION_COMMANDS = {
    "get_transport": ("_cmd_get_transport", False),
    "set_song_settings": ("_cmd_set_song_settings", True),
    "jump_to_cue": ("_cmd_jump_to_cue", True),
    "stop_all_clips": ("_cmd_stop_all_clips", True),
    "back_to_arrangement": ("_cmd_back_to_arrangement", True),

    "get_tracks_overview": ("_cmd_get_tracks_overview", False),
    "check_arrangement_sync": ("_cmd_check_arrangement_sync", False),
    "search_browser": ("_cmd_search_browser", False),
    "get_browser_roots": ("_cmd_get_browser_roots", False),
    "preview_browser": ("_cmd_preview_browser", True),
    "get_drum_pads": ("_cmd_get_drum_pads", False),
    "get_notes": ("_cmd_get_notes", False),
    "modify_notes": ("_cmd_modify_notes", True),
    "get_parameter_page": ("_cmd_get_parameter_page", False),
    "get_device_page": ("_cmd_get_device_page", False),
    "get_rack_chain": ("_cmd_get_rack_chain", False),
    "set_device_patch": ("_cmd_set_device_patch", True),
    "get_plugin_presets": ("_cmd_get_plugin_presets", False),
    "set_plugin_preset": ("_cmd_set_plugin_preset", True),
    "get_clip_automation": ("_cmd_get_clip_automation", False),
    "write_clip_automation": ("_cmd_write_clip_automation", True),
    "get_device_chain": ("_cmd_get_device_chain", False),
    "set_device_parameter_value": ("_cmd_set_device_parameter_value", True),
    "get_rack": ("_cmd_get_rack", False),
    "set_rack_chain": ("_cmd_set_rack_chain", True),
    "get_simpler": ("_cmd_get_simpler", False),
    "edit_simpler": ("_cmd_edit_simpler", True),

    "get_structure": ("_cmd_get_structure", False),
    "get_scenes": ("_cmd_get_scenes", False),
    "fire_scene": ("_cmd_fire_scene", True),
    "edit_structure": ("_cmd_edit_structure", True),
    "get_track_routing": ("_cmd_get_track_routing", False),
    "set_track_routing": ("_cmd_set_track_routing", True),
    "get_mixer_state": ("_cmd_get_mixer_state", False),
    "set_track_mixer": ("_cmd_set_track_mixer", True),
}
SCRIPT_CAPABILITIES += sorted(INTEGRATION_COMMANDS)

# Queue bounds limit the work accepted and executed during one Live callback.
MAX_PENDING_COMMANDS = 64
MAX_COMMANDS_PER_TICK = 8
COMMAND_TIMEOUT = 10.0
LONG_COMMAND_TIMEOUT = 60.0
_command_clock = getattr(time, "monotonic", time.time)


# Focused mutation primitives informed by PR #119; no generic setter command.
MAX_TARGET_IDENTITIES = 4096
MAX_MUTATION_FIELDS = 128


class CommandFailure(ValueError):
    def __init__(self, code, message, details=None):
        ValueError.__init__(self, message)
        self.code = code
        self.details = details or {}


def finite_number(value, label, minimum=None, maximum=None):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(label + " must be a number")
    try:
        result = float(value)
    except OverflowError:
        raise ValueError(label + " must be finite")
    if math.isnan(result) or math.isinf(result):
        raise ValueError(label + " must be finite")
    if minimum is not None and result < minimum or maximum is not None and result > maximum:
        raise ValueError(label + " is outside the supported range")
    return result


def strict_index(value, label, count=None):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(label + " must be a nonnegative integer")
    if count is not None and value >= count:
        raise IndexError(label + " out of range")
    return value


def same_live_object(left, right):
    if left is right:
        return True
    try:
        return bool(left == right)
    except Exception:
        return False


def values_equal(left, right):
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        a, b = finite_number(left, "readback"), finite_number(right, "expected")
        return abs(a - b) <= max(1e-6, 1e-5 * max(abs(a), abs(b)))
    return same_live_object(left, right)


def preflight_changes(changes):
    if not isinstance(changes, (list, tuple)) or len(changes) > MAX_MUTATION_FIELDS:
        raise ValueError("Mutation has too many fields")
    snapshots = []
    seen = set()
    for owner, attr, value in changes:
        key = (id(owner), attr)
        if key in seen:
            raise ValueError("Duplicate mutation field")
        seen.add(key)
        old = getattr(owner, attr)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            finite_number(value, attr)
        snapshots.append((owner, attr, old, value))
    return snapshots


def apply_changes(changes):
    """Synchronous verified setter for properties with immediate host readback."""
    snapshots = preflight_changes(changes)
    attempted = []
    try:
        for owner, attr, old, value in snapshots:
            attempted.append((owner, attr, old))
            setattr(owner, attr, value)
            if not values_equal(getattr(owner, attr), value):
                raise ValueError("Readback mismatch for " + attr)
    except Exception as error:
        failures = []
        for owner, attr, old in reversed(attempted):
            try:
                setattr(owner, attr, old)
                if not values_equal(getattr(owner, attr), old):
                    raise ValueError("restore readback mismatch")
            except Exception as restore_error:
                failures.append({"field": attr, "message": error_text(restore_error)})
        raise CommandFailure("mutation_failed", error_text(error), {
            "rollback_complete": not failures, "rollback_failures": failures,
            "attempted_fields": len(attempted)})
    return {"changed_fields": len(snapshots), "verified": True}


# Safety categories adapted from PR #155; strict validation and host enforcement.
SAFETY_CATEGORIES = ("delete", "playback", "mixer", "routing", "structure", "edit", "undo")
SAFETY_COMMANDS = {
    "delete": set(("delete_track", "delete_clip", "clear_notes_from_clip", "delete_device", "delete_scene", "remove_notes", "delete_arrangement_clip", "clear_drum_pad")),
    "playback": set(("start_playback", "stop_playback", "fire_clip", "stop_clip", "fire_scene", "stop_all_clips", "jump_to_cue", "back_to_arrangement", "preview_browser")),
    "mixer": set(("set_track_mixer", "set_rack_chain")),
    "routing": set(("set_track_routing", "set_track_monitoring", "set_device_routing")),
    "structure": set(("create_midi_track", "create_audio_track", "create_clip", "create_audio_clip", "duplicate_track", "create_return_track", "create_scene", "duplicate_scene", "move_device", "load_browser_item", "load_instrument_or_effect", "map_rack_magnitude", "duplicate_session_clip_to_arrangement", "insert_device", "insert_rack_chain", "copy_drum_pad")),
    "undo": set(("undo", "redo")),
}


def validate_safety_config(raw):
    if not isinstance(raw, dict):
        raise ValueError("Safety configuration must be an object")
    allowed = set(("read_only", "allow", "saved_set_allow", "deny_commands", "allow_commands"))
    if set(raw) - allowed:
        raise ValueError("Unknown safety configuration fields")
    cfg = {"read_only": False, "allow": dict((c, c != "delete") for c in SAFETY_CATEGORIES),
           "saved_set_allow": {"delete": False}, "deny_commands": [], "allow_commands": []}
    if "read_only" in raw:
        if type(raw["read_only"]) is not bool:
            raise ValueError("read_only must be a JSON boolean")
        cfg["read_only"] = raw["read_only"]
    for key in ("allow", "saved_set_allow"):
        if key not in raw:
            continue
        value = raw[key]
        if not isinstance(value, dict) or set(value) - set(SAFETY_CATEGORIES):
            raise ValueError(key + " must be an object with known categories")
        if any(type(on) is not bool for on in value.values()):
            raise ValueError(key + " values must be JSON booleans")
        cfg[key].update(value)
    for key in ("deny_commands", "allow_commands"):
        if key in raw:
            value = raw[key]
            if not isinstance(value, list) or any(not isinstance(c, string_types) or c not in SCRIPT_CAPABILITIES for c in value):
                raise ValueError(key + " must be a list of known command names")
            cfg[key] = list(value)
    return cfg


def load_safety_config():
    explicit = os.environ.get("ABLETON_MCP_SAFETY_CONFIG")
    path = explicit or os.path.join(os.path.expanduser("~"), ".config", "ableton-mcp", "safety.json")
    if not explicit and not os.path.exists(path):
        return validate_safety_config({})
    with open(path, "r") as source:
        text = source.read(65537)
    if len(text) > 65536:
        raise ValueError("Safety configuration exceeds 64 KiB")
    return validate_safety_config(json.loads(text))


_WAIT_FOR_TICK = object()


def _omitted(report, description):
    """Keep the count even when only a few examples fit in the reply."""
    if report is not None:
        report["omission_count"] += 1
        if len(report["omissions"]) < 8:
            report["omissions"].append(description[:160])


class DeferredOperation(object):
    """Owned by one request; advanced only from the bounded display callback."""
    def __init__(self, step, cleanup=None, max_ticks=50):
        self.step = step
        self.cleanup = cleanup
        self.max_ticks = max_ticks
        self.ticks = 0
        self.end_undo = None
        self.closed = False

    def poll(self):
        self.ticks += 1
        if self.ticks > self.max_ticks:
            raise CommandFailure("completion_timeout", "Host completion was not observed; outcome unknown; do not automatically retry")
        return self.step()

    def close(self, failed=False):
        if self.closed:
            return
        self.closed = True
        try:
            if self.cleanup:
                self.cleanup(failed)
        finally:
            if self.end_undo:
                self.end_undo()


class _CommandRequest(object):
    def __init__(self, command, deadline, client=None):
        self.client = client
        self.command = command
        self.deadline = deadline
        self.completed = threading.Event()
        self._lock = threading.Lock()
        self._state = "pending"
        self.response = None

    def begin(self):
        with self._lock:
            if self._state != "pending":
                return False
            if _command_clock() >= self.deadline:
                self._cancel("Timeout waiting for operation to complete")
                return False
            self._state = "running"
            return True

    def complete(self, response):
        with self._lock:
            if self._state == "running":
                self._state = "complete"
                self.response = response
                self.completed.set()

    def _cancel(self, message):
        if self._state in ("complete", "cancelled"):
            return
        if self._state == "running":
            message += "; operation started, outcome unknown; do not automatically retry"
        else:
            message += "; command not executed"
        self._state = "cancelled"
        self.response = {"status": "error", "message": message}
        self.completed.set()

    def cancel(self, message):
        with self._lock:
            self._cancel(message)


# ── Note validation (pure; no Live dependency so it can be unit-tested) ──────

# Defaults for fields a note dict may omit. release_velocity 64 is the MIDI
# standard "no release velocity" value and what Live itself writes.
NOTE_DEFAULTS = {
    "start_time": 0.0,
    "duration": 0.25,
    "velocity": 100.0,
    "mute": False,
    "probability": 1.0,
    "velocity_deviation": 0.0,
    "release_velocity": 64.0,
}

# Fields that only the modern add_new_notes API can store; the legacy
# set_notes tuple carries pitch/start/duration/velocity/mute only.
EXTENDED_NOTE_FIELDS = ("probability", "velocity_deviation", "release_velocity")


def _is_number(value):
    # bool is an int subclass; True as a velocity is a caller bug, not 1.
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_finite(value):
    """False for NaN, +/-inf, and ints too large to convert to float."""
    try:
        value = float(value)
    except OverflowError:
        return False
    return value == value and value not in (float("inf"), float("-inf"))


def _short_repr(value, limit=40):
    """repr() for error messages that cannot itself fail or flood the log.

    Python 3.11+ refuses to repr ints with more than ~4300 digits.
    """
    try:
        text = repr(value)
    except Exception:
        return "<%s too large to display>" % type(value).__name__
    return text if len(text) <= limit else text[:limit] + "..."


def normalize_note_specs(notes):
    """Validate note dicts and fill defaults.

    Returns a list of dicts with exactly the keys pitch, start_time, duration,
    velocity, mute, probability, velocity_deviation, release_velocity.
    Unknown keys (e.g. note_id from get_clip_notes) are ignored.

    Raises ValueError naming the first offending note and field. Out-of-range
    values are rejected, never clamped: a silently corrected note is exactly
    the kind of agent/UI mismatch this is meant to prevent.
    """
    if not isinstance(notes, (list, tuple)):
        raise ValueError("notes must be a list of note objects")

    def fail(i, msg):
        raise ValueError("Invalid note at index %d: %s" % (i, msg))

    def number(i, note, key, lo=None, hi=None, lo_open=False):
        value = note.get(key, NOTE_DEFAULTS.get(key))
        if not _is_number(value):
            fail(i, "%s must be a number, got %s" % (key, _short_repr(value)))
        if not _is_finite(value):
            fail(i, "%s must be a finite number, got %s" % (key, _short_repr(value)))
        value = float(value)
        if lo is not None and (value <= lo if lo_open else value < lo):
            fail(i, "%s must be %s %s, got %s"
                 % (key, ">" if lo_open else ">=", lo, _short_repr(note.get(key))))
        if hi is not None and value > hi:
            fail(i, "%s must be <= %s, got %s" % (key, hi, _short_repr(note.get(key))))
        return value

    if len(notes) > 10000:
        raise ValueError("At most 10000 notes may be written per command")
    result = []
    for i, note in enumerate(notes):
        if not isinstance(note, dict):
            fail(i, "expected an object, got %s" % _short_repr(note))
        if "pitch" not in note:
            fail(i, "pitch is required")
        pitch = note["pitch"]
        # Ints need no conversion (a huge one simply fails the range check).
        # Floats are checked for finiteness before int(): int() raises its own
        # ValueError/OverflowError on NaN/inf, losing the index and field name.
        if not _is_number(pitch) or (
                isinstance(pitch, float)
                and (not _is_finite(pitch) or pitch != int(pitch))):
            fail(i, "pitch must be an integer, got %s" % _short_repr(pitch))
        pitch = int(pitch)
        if pitch < 0 or pitch > 127:
            fail(i, "pitch must be in 0..127, got %s" % _short_repr(pitch))

        mute = note.get("mute", NOTE_DEFAULTS["mute"])
        if isinstance(mute, bool):
            pass
        elif _is_number(mute) and mute in (0, 1):
            mute = bool(mute)
        else:
            fail(i, "mute must be a boolean, got %s" % _short_repr(mute))

        result.append({
            "pitch": pitch,
            "start_time": number(i, note, "start_time"),
            "duration": number(i, note, "duration", lo=0.0, lo_open=True),
            "velocity": number(i, note, "velocity", lo=0, hi=127),
            "mute": mute,
            "probability": number(i, note, "probability", lo=0, hi=1),
            "velocity_deviation": number(i, note, "velocity_deviation", lo=-127, hi=127),
            "release_velocity": number(i, note, "release_velocity", lo=0, hi=127),
        })
    return result


def extended_fields_in(notes):
    """Extended field names the caller set explicitly on any note."""
    present = set()
    for note in notes:
        if isinstance(note, dict):
            for key in EXTENDED_NOTE_FIELDS:
                if key in note:
                    present.add(key)
    return sorted(present)


LEGACY_NOTE_FIELDS = ("pitch", "start_time", "duration", "velocity", "mute")


def _legacy_note_tuple(spec):
    velocity = spec["velocity"]
    if velocity != int(velocity):
        raise ValueError("This Live version requires a whole-number MIDI velocity (0..127)")
    return (spec["pitch"], spec["start_time"], spec["duration"], int(velocity), spec["mute"])


def _note_window(clip):
    # A non-zero loop start means clip.length alone can miss the last notes.
    start = min(0.0, float(getattr(clip, "start_marker", 0)), float(getattr(clip, "loop_start", 0)))
    end = max(float(clip.length), float(getattr(clip, "end_marker", 0)), float(getattr(clip, "loop_end", 0)))
    return start, end - start


def step_sequencer_error(midi_clip_type):
    kind = ("a Step Sequencer clip" if midi_clip_type == 1
            else "not a standard MIDI clip")
    return ("Clip is %s (midi_clip_type=%s); notes written via the Live API "
            "are stored invisibly (not shown or played). Convert the clip to "
            "MIDI first." % (kind, midi_clip_type))


def create_instance(c_instance):
    """Create and return the AbletonMCP script instance"""
    return AbletonMCP(c_instance)

class AbletonMCP(ControlSurface):
    """AbletonMCP Remote Script for Ableton Live"""
    
    def __init__(self, c_instance):
        """Initialize the control surface"""
        ControlSurface.__init__(self, c_instance)
        self.log_message(
            "AbletonMCP Remote Script initializing... (script v%s)"
            % SCRIPT_VERSION
        )
        
        # Socket server for communication
        self.server = None
        self.server_thread = None
        self.running = False
        self._listen_after = None
        self._listen_delay = 0.25
        
        # Cache the song reference for easier access
        self._song = self.song()

        # Passive human-UI event queue (drained by MCP → Supabase)
        self._passive_events = []
        self._passive_lock = threading.Lock()
        self._passive_max = 500
        self._passive_track_count = None
        self._passive_track_bindings = []  # (track, [(add_name, callback), ...]) for cleanup
        self._song_passive_callbacks = []
        
        self._initialize_command_dispatch()

        # Start the socket server
        self.start_server()

        # The local profile does not collect or poll for human edits.
        self._passive_enabled = False
        if os.environ.get("ABLETON_MCP_PASSIVE_LISTENERS") == "1":
            try:
                self._setup_passive_listeners()
                self._passive_enabled = True
            except Exception as e:
                self.log_message("Passive listener setup failed: " + error_text(e))
        
        self.log_message("AbletonMCP initialized")
        
        if self.running:
            self.show_message("AbletonMCP: Listening for commands on port " + text_type(DEFAULT_PORT))
    
    def disconnect(self):
        """Called when Ableton closes or the control surface is removed"""
        self.log_message("AbletonMCP disconnecting...")
        self.running = False
        self._listen_after = None
        self._shutdown_commands()

        try:
            self._teardown_passive_listeners()
        except Exception as e:
            self.log_message("Passive listener teardown error: " + error_text(e))
        
        # Stop the server
        if self.server:
            try:
                self.server.close()
            except:
                pass
        
        # Daemon workers wake on socket shutdown. Never join on the Live thread.
        ControlSurface.disconnect(self)

    def start_server(self):
        if self.running or self._command_stopped:
            return
        retrying = self._listen_after is not None
        self._listen_after = None
        try:
            self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                self.server.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:
                self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.server.bind((HOST, DEFAULT_PORT))
            self.server.listen(5)
            self.server.settimeout(0.1)
            self.running = True
            self.server_thread = threading.Thread(target=self._server_thread)
            self.server_thread.daemon = True
            self.server_thread.start()
            self._listen_delay = 0.25
            self.log_message("Server started on port " + text_type(DEFAULT_PORT))
        except Exception as error:
            self.running = False
            if self.server:
                self.server.close()
            message = "AbletonMCP: Cannot listen on %s:%s. %s" % (HOST, DEFAULT_PORT, error_text(error))
            # A Set switch can initialize the next surface before Windows has
            # released the old exclusive listener. Never wait on Live's thread.
            code = getattr(error, "winerror", None) or getattr(error, "errno", None)
            if code in (errno.EADDRINUSE, 10048, 10013):
                self._listen_after = _command_clock() + self._listen_delay
                self._listen_delay = min(5.0, self._listen_delay * 2)
                if not retrying:
                    self.log_message(message + " Retrying automatically.")
                return
            self.log_message(message)
            self.show_message(message)

    def _server_thread(self):
        # No Live API calls here, including ControlSurface.log_message.
        while self.running:
            try:
                client, _ = self.server.accept()
            except socket.timeout:
                continue
            except (socket.error, OSError):
                if self.running:
                    time.sleep(0.2)
                continue
            with self._command_lock:
                if self._command_stopped or len(self._clients) >= 8:
                    client.close()
                    continue
                self._clients.add(client)
            worker = threading.Thread(target=self._handle_client, args=(client,))
            worker.daemon = True
            try:
                worker.start()
            except RuntimeError:
                with self._command_lock:
                    self._clients.discard(client)
                client.close()

    def _handle_client(self, client):
        """Read UTF-8 objects, including fragmented or coalesced requests.

        New clients terminate commands with LF. Accept upstream clients that
        send a complete JSON object without LF and wait for a single reply.
        """
        decoder = json.JSONDecoder()
        buffer = b""
        deadline = None
        try:
            while self.running:
                remaining = deadline - _command_clock() if deadline else None
                if remaining is not None and remaining <= 0:
                    raise ValueError("Timed out reading incomplete JSON command")
                client.settimeout(remaining)
                data = client.recv(8192)
                if not data:
                    break
                if not buffer:
                    deadline = _command_clock() + COMMAND_TIMEOUT
                buffer += data
                while buffer.strip():
                    if len(buffer) > MAX_REQUEST_BYTES:
                        raise ValueError("Request exceeds %d bytes" % MAX_REQUEST_BYTES)
                    line, separator, rest = buffer.partition(b"\n")
                    if not line.strip():
                        buffer = rest
                        continue
                    try:
                        decoded = line.decode("utf-8").strip()
                    except UnicodeDecodeError as error:
                        if not separator and error.reason == "unexpected end of data":
                            break
                        raise
                    try:
                        command, end = decoder.raw_decode(decoded)
                    except ValueError:
                        if separator:
                            raise ValueError("Invalid JSON command")
                        break
                    buffer = decoded[end:].lstrip().encode("utf-8") + separator + rest
                    if not isinstance(command, dict):
                        raise ValueError("Expected a JSON command object")
                    response = self._process_command(command, client=client)
                    client.settimeout(COMMAND_TIMEOUT)
                    payload = json.dumps(response, allow_nan=False, separators=(",", ":")).encode("utf-8")
                    client.sendall(payload + b"\n" if command.get("response_frame") == "lf" else payload)
                    deadline = _command_clock() + COMMAND_TIMEOUT
                if not buffer.strip():
                    buffer = b""
                    deadline = None
        except socket.timeout:
            # A partial command expired. Never execute it after its deadline.
            try:
                client.settimeout(1.0)
                client.sendall(b'{"status":"error","message":"Incomplete command timed out"}\n')
            except (socket.error, OSError):
                pass
        except (socket.error, OSError):
            pass
        except Exception as error:
            try:
                client.settimeout(1.0)
                client.sendall(json.dumps({"status": "error", "message": error_text(error)}).encode("utf-8") + b"\n")
            except Exception:
                pass
        finally:
            with self._command_lock:
                self._clients.discard(client)
            client.close()

    def _initialize_command_dispatch(self):
        """Called during Live's main-thread control-surface construction."""
        self._set_id = uuid.uuid4().hex
        self._set_owner = getattr(self, "_song", None)
        self._edit_epoch = 0
        self._command_thread = threading.current_thread().ident
        self._command_queue = queue.Queue(maxsize=MAX_PENDING_COMMANDS)
        self._command_lock = threading.Lock()
        self._command_requests = set()
        self._command_stopped = False
        self._active_deferred = None
        self._background_deferred = []
        self._clients = set()

    def update_display(self):
        """Live calls this on its main thread; socket workers only enqueue."""
        ControlSurface.update_display(self)
        due = getattr(self, "_listen_after", None)
        if due is not None and not self._command_stopped and _command_clock() >= due:
            self.start_server()
        self._drain_commands()

    def _advance_operation(self, request, operation):
        if request.completed.is_set() or self._command_stopped or self._client_disconnected(request.client) or _command_clock() >= request.deadline:
            request.cancel("Deferred operation cancelled")
            try:
                operation.close(failed=True)
            except Exception as error:
                self._log_command_error("Deferred cancellation cleanup failed", error)
            return True
        try:
            result = operation.poll()
            if result is _WAIT_FOR_TICK:
                return False
            operation.close()
            request.complete({"status": "success", "result": result})
        except Exception as error:
            response = self._command_error_response(request.command.get("type"), error)
            try:
                operation.close(failed=True)
            except Exception as cleanup_error:
                response["error"]["details"]["cleanup_error"] = error_text(cleanup_error)
                response["error"]["details"]["rollback_complete"] = False
            request.complete(response)
        return True

    def _drain_commands(self):
        if threading.current_thread().ident != self._command_thread:
            raise RuntimeError("Command queue must be drained on Live's main thread")
        # Read-only background jobs yield to normal requests and rotate fairly.
        for _ in range(min(4, len(self._background_deferred))):
            pair = self._background_deferred.pop(0)
            if not self._advance_operation(*pair): self._background_deferred.append(pair)
        if self._active_deferred is not None:
            if self._advance_operation(*self._active_deferred): self._active_deferred = None
            return
        for _ in range(MAX_COMMANDS_PER_TICK):
            try:
                request = self._command_queue.get_nowait()
            except queue.Empty:
                break
            if self._client_disconnected(request.client):
                request.cancel("Client disconnected")
            elif request.begin():
                result = self._execute_command(request.command)
                if isinstance(result, DeferredOperation):
                    if result.exclusive:
                        self._active_deferred = (request, result)
                        break
                    self._background_deferred.append((request, result))
                else:
                    request.complete(result)


    def _shutdown_commands(self):
        with self._command_lock:
            self._command_stopped = True
            self._target_identities = []
            for request in self._command_requests:
                request.cancel("Remote Script disconnected")
            clients = list(self._clients)
        active = self._active_deferred
        self._active_deferred = None
        if active is not None:
            try:
                active[1].close(failed=True)
            except Exception as error:
                self._log_command_error("Shutdown cleanup failed", error)
        background = self._background_deferred
        self._background_deferred = []
        for request, operation in background:
            try: operation.close(failed=True)
            except Exception as error: self._log_command_error("Background cleanup failed", error)
        # Wake workers blocked in recv(), without joining them on Live's thread.
        for client in clients:
            try:
                client.shutdown(socket.SHUT_RDWR)
            except (socket.error, OSError, AttributeError):
                pass
            try:
                client.close()
            except (socket.error, OSError):
                pass

    def _client_disconnected(self, client):
        if client is None:
            return False
        try:
            readable, _, _ = select.select([client], [], [], 0)
            return bool(readable) and not client.recv(1, socket.MSG_PEEK)
        except (socket.error, select.error, OSError, ValueError):
            return True

    def _process_command(self, command, client=None):
        """Wait on a bounded main-thread handoff, never execute on a worker."""
        if threading.current_thread().ident == self._command_thread:
            return {"status": "error", "message": "Command handoff requires a socket worker"}
        if not isinstance(command, dict):
            return {"status": "error", "message": "Command must be an object"}
        params = command.get("params")
        checkpoint = (command.get("type") == "get_session_snapshot" and isinstance(params, dict)
                      and params.get("strict") is True)
        timeout = LONG_COMMAND_TIMEOUT if checkpoint or command.get("type") == "create_audio_clip" else COMMAND_TIMEOUT
        request = _CommandRequest(command, _command_clock() + timeout, client)
        with self._command_lock:
            if self._command_stopped:
                return {"status": "error", "message": "Remote Script disconnected"}
            if len(self._command_requests) >= MAX_PENDING_COMMANDS:
                return {"status": "error", "message": "Main-thread command queue is full; command not executed"}
            try:
                self._command_queue.put_nowait(request)
            except queue.Full:
                return {"status": "error", "message": "Main-thread command queue is full; command not executed"}
            self._command_requests.add(request)
        try:
            while not request.completed.is_set():
                if self._client_disconnected(client):
                    request.cancel("Client disconnected")
                    break
                remaining = request.deadline - _command_clock()
                if remaining <= 0:
                    request.cancel("Timeout waiting for operation to complete")
                    break
                request.completed.wait(min(0.05, remaining))
            return request.response
        finally:
            with self._command_lock:
                self._command_requests.discard(request)

    def _log_command_error(self, context, error):
        self.log_message("{0}: {1}".format(context, error_text(error)))
        if not isinstance(error, EXPECTED_COMMAND_ERRORS):
            self.log_message(traceback.format_exc())

    def _check_safety(self, command_type, category=None):
        mutating = self._is_mutating_command(command_type) or category is not None
        try:
            cfg = load_safety_config()
        except Exception as error:
            if mutating:
                raise CommandFailure("safety_refused", "Invalid safety configuration: " + error_text(error))
            return
        if command_type in cfg["deny_commands"]:
            raise CommandFailure("safety_refused", "Command is denied by safety configuration")
        if not mutating:
            return
        category = category or next((c for c, names in SAFETY_COMMANDS.items() if command_type in names), "edit")
        if cfg["read_only"] or not cfg["allow"][category]:
            raise CommandFailure("safety_refused", "Safety policy refuses " + category)
        if cfg["saved_set_allow"].get(category) is False:
            # Unknown saved state is treated as saved, never as permission.
            path = getattr(self._song, "file_path", None)
            if path is None or path != "":
                raise CommandFailure("safety_refused", "Safety policy refuses this operation in saved or unknown sets")


    def _command_error_response(self, command_type, error):
        self._log_command_error("Error processing " + text_type(command_type), error)
        code = getattr(error, "code", "invalid_request" if isinstance(error, (ValueError, IndexError)) else "execution_failed")
        return {"status": "error", "message": error_text(error), "error": {
            "code": code, "command": command_type, "details": getattr(error, "details", {})}}

    def _is_mutating_command(self, command_type):
        if isinstance(command_type, string_types) and command_type in INTEGRATION_COMMANDS:
            return INTEGRATION_COMMANDS[command_type][1]
        return command_type in SCRIPT_CAPABILITIES and not (
            command_type.startswith("get_") or command_type in ("inspect_rack", "drain_passive_events"))

    def _execute_command(self, command):
        command_type = command.get("type") if isinstance(command, dict) else None
        begin = end = None
        if not isinstance(command_type, string_types):
            return {"status": "error", "message": "Command requires a string type"}
        if self._is_mutating_command(command_type) and command_type not in ("undo", "redo"):
            song = getattr(self, "_song", None)
            begin = getattr(song, "begin_undo_step", None)
            end = getattr(song, "end_undo_step", None)
        opened = False
        deferred = False
        try:
            # Guard before opening an undo step. Never forward the session key
            # to handlers that enforce a command-specific parameter whitelist.
            params = command.get("params")
            if isinstance(params, dict) and ("set_id" in params or "require_stopped" in params):
                args = dict(params)
                if "set_id" in args and args.pop("set_id") != self._current_set_id():
                    raise CommandFailure("stale_set", "The Live Set changed. Inspect the new Set before editing.")
                if args.pop("require_stopped", False) and any(
                        getattr(self._song, f, False) for f in ("is_playing", "record_mode", "session_record")):
                    raise CommandFailure("transport_running", "Stop playback and recording before this edit.")
                command = dict(command, params=args)
            self._check_safety(command_type)
            if self._is_mutating_command(command_type):
                self._edit_epoch += 1
            if callable(begin) and callable(end):
                begin()
                opened = True
            response = self._execute_command_body(command)
            operation = response.get("result") if response.get("status") == "success" else None
            if isinstance(operation, DeferredOperation):
                operation.exclusive = self._is_mutating_command(command_type)
                operation.end_undo = end if opened else None
                deferred = True
                return operation
            return response
        except Exception as error:
            return self._command_error_response(command_type, error)
        finally:
            if opened and not deferred:
                try:
                    end()
                except Exception as error:
                    return self._command_error_response(command_type, error)



    def _execute_command_body(self, command):
        """Process a command from the client and return a response"""
        if not isinstance(command, dict) or not isinstance(command.get("type"), string_types) or not isinstance(command.get("params", {}), dict):
            return {"status": "error", "message": "Command requires a string type and object params"}
        command_type = command.get("type", "")
        params = command.get("params", {})
        
        # Initialize response
        response = {
            "status": "success",
            "result": {}
        }
        
        try:
            if command_type in ("set_track_name", "set_clip_name", "set_arrangement_clip_name"):
                if not isinstance(params.get("name"), string_types) or len(params["name"]) > 256:
                    raise ValueError("Supply a name up to 256 characters")
            if command_type in ("set_track_name", "set_clip_name", "fire_clip", "stop_clip",
                                "delete_clip", "clear_notes_from_clip"):
                self._guard_direct_target(params, command_type != "set_track_name")
            # Route the command to the appropriate handler
            if command_type in INTEGRATION_COMMANDS:
                response["result"] = getattr(self, INTEGRATION_COMMANDS[command_type][0])(params)
            elif command_type == "get_locators":
                response["result"] = self._get_locators(params)
            elif command_type == "get_target_identity":
                response["result"] = self._get_target_identity(params)
            elif command_type == "get_script_info":
                response["result"] = self._get_script_info()
            elif command_type == "get_session_info":
                response["result"] = self._get_session_info()
            elif command_type == "get_track_info":
                track_index = params.get("track_index", 0)
                if params.get("include_device_ids"):
                    response["result"] = self._get_track_info(track_index, params.get("offset", 0),
                                                              params.get("limit", 32), include_device_ids=True)
                elif "limit" in params or "offset" in params:
                    response["result"] = self._get_track_info(track_index, params.get("offset", 0), params.get("limit", 32))
                else:
                    response["result"] = self._get_track_info(track_index)
            elif command_type == "create_midi_track":
                index = params.get("index", -1)
                response["result"] = self._create_midi_track(index)
            elif command_type == "create_audio_track":
                index = params.get("index", -1)
                response["result"] = self._create_audio_track(index)
            elif command_type == "set_track_name":
                track_index = params.get("track_index", 0)
                name = params.get("name", "")
                response["result"] = self._set_track_name(track_index, name)
            elif command_type == "create_clip":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                length = params.get("length", 4.0)
                response["result"] = self._create_clip(track_index, clip_index, length, params)
            elif command_type == "create_audio_clip":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                path = params.get("path", "")
                response["result"] = self._create_audio_clip(track_index, clip_index, path)
            elif command_type == "add_notes_to_clip":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                notes = params.get("notes", [])
                response["result"] = self._add_notes_to_clip(track_index, clip_index, notes, params)
            elif command_type == "clear_notes_from_clip":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                response["result"] = self._clear_notes_from_clip(track_index, clip_index)
            elif command_type == "set_clip_name":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                name = params.get("name", "")
                response["result"] = self._set_clip_name(track_index, clip_index, name)
            elif command_type == "set_arrangement_clip_name":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                name = params.get("name", "")
                response["result"] = self._set_arrangement_clip_name(track_index, clip_index, name)
            elif command_type == "set_tempo":
                tempo = params.get("tempo", 120.0)
                response["result"] = self._set_tempo(tempo)
            elif command_type == "fire_clip":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                response["result"] = self._fire_clip(track_index, clip_index)
            elif command_type == "stop_clip":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                response["result"] = self._stop_clip(track_index, clip_index)
            elif command_type == "delete_clip":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                response["result"] = self._delete_clip(track_index, clip_index)
            elif command_type == "start_playback":
                response["result"] = self._start_playback()
            elif command_type == "stop_playback":
                response["result"] = self._stop_playback()
            elif command_type == "load_instrument_or_effect":
                track_index = params.get("track_index", 0)
                uri = params.get("uri", "")
                response["result"] = self._load_instrument_or_effect(track_index, uri)
            elif command_type == "load_browser_item":
                track_index = params.get("track_index", 0)
                item_uri = params.get("item_uri", "")
                response["result"] = self._load_browser_item(track_index, item_uri, params)
            # ── Arrangement view commands ──────────────────────────────
            elif command_type == "switch_to_arrangement_view":
                response["result"] = self._switch_to_arrangement_view()
            elif command_type == "set_current_song_time":
                time_val = params.get("time", 0.0)
                response["result"] = self._set_current_song_time(time_val)
            elif command_type == "duplicate_session_clip_to_arrangement":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                destination_time = params.get("destination_time", 0.0)
                response["result"] = self._duplicate_session_clip_to_arrangement(
                    track_index, clip_index, destination_time, params)
            elif command_type == "map_rack_magnitude":
                track_index = params.get("track_index", 0)
                device_index = params.get("device_index", 0)
                macro_name = params.get("macro_name", "Magnitude")
                response["result"] = self._map_rack_magnitude(
                    track_index, device_index, macro_name)
            elif command_type == "inspect_rack":
                track_index = params.get("track_index", 0)
                device_index = params.get("device_index", 0)
                response["result"] = self._inspect_rack(track_index, device_index)
            elif command_type == "create_locator":
                name = params.get("name", "")
                time_val = params.get("time", 0.0)
                response["result"] = self._create_locator(name, time_val)

            elif command_type == "get_browser_item":
                uri = params.get("uri", None)
                path = params.get("path", None)
                response["result"] = self._get_browser_item(uri, path)
            elif command_type == "get_browser_categories":
                category_type = params.get("category_type", "all")
                response["result"] = self.get_browser_tree(category_type)
            elif command_type == "get_browser_items":
                path = params.get("path", "")
                item_type = params.get("item_type", "all")
                page = self.get_browser_items_at_path(path, params.get("offset", 0), params.get("limit", 20))
                if item_type in ("device", "loadable", "folder"):
                    page["items"] = [item for item in page["items"] if item["is_" + item_type]]
                elif item_type != "all":
                    raise ValueError("item_type must be all, device, loadable or folder")
                response["result"] = page
            # Add the new browser commands
            elif command_type == "get_browser_tree":
                category_type = params.get("category_type", "all")
                response["result"] = self.get_browser_tree(category_type)
            elif command_type == "get_browser_items_at_path":
                path = params.get("path", "")
                if "offset" in params or "limit" in params:
                    response["result"] = self.get_browser_items_at_path(
                        path, params.get("offset", 0), params.get("limit", 20))
                else:
                    response["result"] = self.get_browser_items_at_path(path)
            # Read-only arrangement command
            elif command_type == "get_arrangement_clips":
                track_index = params.get("track_index", 0)
                response["result"] = self._get_arrangement_clips(track_index)
            # Dataset / state-snapshot reads
            elif command_type == "get_clip_notes":
                track_index = params.get("track_index", 0)
                clip_index = params.get("clip_index", 0)
                response["result"] = self._get_clip_notes(track_index, clip_index)
            elif command_type == "get_device_parameters":
                track_index = params.get("track_index", 0)
                device_index = params.get("device_index", 0)
                response["result"] = self._get_device_parameters(track_index, device_index)
            elif command_type == "get_session_snapshot":
                include_notes = params.get("include_notes", True)
                include_params = params.get("include_params", True)
                if params.get("strict") is True:
                    response["result"] = self._checkpoint_snapshot(include_notes, include_params)
                else:
                    response["result"] = self._get_session_snapshot(
                        include_notes=include_notes, include_params=include_params)
            elif command_type == "drain_passive_events":
                response["result"] = self._drain_passive_events()
            elif command_type == "set_device_parameter":
                response["result"] = self._set_device_parameter(
                    params.get("track_index", 0),
                    params.get("device_index", 0),
                    params.get("parameter_index", 0),
                    params.get("value", 0.0),
                )
            else:
                response["status"] = "error"
                response["message"] = "Unknown command: " + command_type
        except Exception as e:
            return self._command_error_response(command_type, e)

        return response

    # Command implementations

    def _current_set_id(self):
        song = getattr(self, "_song", None)
        if not same_live_object(self._set_owner, song):
            self._set_owner = song
            self._set_id = uuid.uuid4().hex
            self._target_identities = []
        return self._set_id

    def _get_script_info(self):
        """Handshake payload for MCP server version / capability checks."""
        app = self.application()
        version = None
        try:
            version = "%d.%d.%d" % (app.get_major_version(), app.get_minor_version(), app.get_bugfix_version())
        except (AttributeError, RuntimeError, TypeError):
            if callable(getattr(app, "get_version_string", None)):
                version = app.get_version_string()
        track = next(iter(getattr(getattr(self, "_song", None), "tracks", ())), None)
        slot = next(iter(getattr(track, "clip_slots", ())), None)
        return {
            "name": "AbletonMCP",
            "live": version,
            "python": sys.version.split()[0],
            "host_features": {
                "arrangement_clips": hasattr(track, "arrangement_clips"),
                "copy_to_arrangement": callable(getattr(track, "duplicate_clip_to_arrangement", None)),
                "import_audio": callable(getattr(slot, "create_audio_clip", None)),
            },
            "script_version": SCRIPT_VERSION,
            "set_id": self._current_set_id(),
            "guarded_controls": True,
            "response_frame": "lf",
            "protocol_version": PROTOCOL_VERSION,
            "port": DEFAULT_PORT,
            "capabilities": list(SCRIPT_CAPABILITIES),
            "snapshot_schema": "ableton_mcp_snapshot_v2",
            "passive_listeners": getattr(self, "_passive_enabled", False),
        }
    
    def _safe_song_property(self, attr, cast, default):
        """Read self._song.<attr> with cast, returning default on common failures.
        Catches only narrow exceptions so genuine bugs still surface."""
        try:
            return cast(getattr(self._song, attr))
        except (AttributeError, TypeError, ValueError, RuntimeError, OverflowError):
            return default

    def _get_session_info(self):
        """Get information about the current session"""
        try:
            result = {
                "tempo": self._song.tempo,
                "signature_numerator": self._song.signature_numerator,
                "signature_denominator": self._song.signature_denominator,
                "track_count": len(self._song.tracks),
                "return_track_count": len(self._song.return_tracks),
                "master_track": {
                    "name": "Master",
                    "volume": self._song.master_track.mixer_device.volume.value,
                    "panning": self._song.master_track.mixer_device.panning.value
                },
                # Read via _safe_song_property so an attribute missing on a
                # given Live version falls back to its default.
                "is_playing":        self._safe_song_property("is_playing",        bool,  False),
                "current_song_time": self._safe_song_property("current_song_time", float, 0.0),
                "song_length":       self._safe_song_property("song_length",       float, 0.0),
                "loop":              self._safe_song_property("loop",              bool,  False),
                "loop_start":        self._safe_song_property("loop_start",        float, 0.0),
                "loop_length":       self._safe_song_property("loop_length",       float, 0.0),
            }
            result.update({
                "root_note": self._safe_song_property("root_note", int, None),
                "scale_name": self._safe_song_property("scale_name", text_type, None),
                "name": self._safe_song_property("name", text_type, None),
            })
            result["master_track"].update(self._output_meters(self._song.master_track))
            return result
        except Exception as e:
            self.log_message("Error getting session info: " + error_text(e))
            raise
    
    def _get_track_info(self, track_index, offset=0, limit=None, include_device_ids=False):
        """Get information about a track"""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            
            track = self._song.tracks[track_index]
            
            # Get clip slots
            clip_slots = []
            slots = track.clip_slots
            strict_index(offset, "offset")
            if limit is not None and not 1 <= strict_index(limit, "limit") <= 128:
                raise ValueError("limit must be 1..128")
            end = min(offset + limit, len(slots)) if limit else len(slots)
            for slot_index in range(offset, end):
                slot = slots[slot_index]
                if limit and not slot.has_clip:
                    continue
                clip_info = None
                if slot.has_clip:
                    clip = slot.clip
                    clip_info = {
                        "name": clip.name,
                        "length": clip.length,
                        "is_playing": clip.is_playing,
                        "is_recording": clip.is_recording
                    }
                
                if clip_info is not None:
                    clip_info.update(self._clip_type_info(clip))

                clip_slots.append({
                    "index": slot_index,
                    "has_clip": slot.has_clip,
                    "clip": clip_info
                })
            
            # Get devices
            devices = []
            for device_index, device in enumerate(track.devices):
                devices.append({
                    "index": device_index,
                    "name": device.name,
                    "class_name": device.class_name,
                    "type": self._get_device_type(device)
                })
                if include_device_ids:
                    devices[-1]["target_id"] = self._identity_for(device)
            
            result = {
                "index": track_index,
                "name": track.name,
                "is_audio_track": track.has_audio_input,
                "is_midi_track": track.has_midi_input,
                "mute": track.mute,
                "solo": track.solo,
                "arm": self._safe_arm(track),
                "volume": track.mixer_device.volume.value,
                "panning": track.mixer_device.panning.value,
                "clip_slots": clip_slots,
                "devices": devices
            }
            if limit:
                result.update(slot_count=len(slots), target_id=self._identity_for(track))
                if end < len(slots):
                    result["next_offset"] = end
            result.update(self._output_meters(track))
            return result
        except Exception as e:
            self.log_message("Error getting track info: " + error_text(e))
            raise
    
    def _output_meters(self, track):
        """Read Live Track output meters; unsupported/invalid values are null."""
        result = {}
        for name in ("output_meter_left", "output_meter_right", "output_meter_level"):
            try:
                value = float(getattr(track, name))
                if math.isnan(value) or math.isinf(value) or not 0.0 <= value <= 1.0:
                    value = None
            except (AttributeError, RuntimeError, TypeError, ValueError, OverflowError):
                value = None
            result[name] = value
        return result

    def _cmd_get_transport(self, params):
        song = self._song
        result = {"supported_settings": []}
        keys = ("tempo", "signature_numerator", "signature_denominator", "metronome", "overdub", "arrangement_overdub", "groove_amount", "swing_amount", "root_note", "scale_mode")
        for key in keys + ("is_playing", "current_song_time", "loop", "loop_start", "loop_length"):
            try:
                value = getattr(song, key)
                if isinstance(value, (int, float)) and not isinstance(value, bool): finite_number(value, key)
                result[key] = value
                if key in keys: result["supported_settings"].append(key)
            except (AttributeError, RuntimeError, ValueError) as error:
                result[key] = None
                result.setdefault("unavailable", {})[key] = error_text(error)
        return result

    def _cmd_set_song_settings(self, params):
        bools = {"metronome", "overdub", "arrangement_overdub", "scale_mode"}
        numbers = {"tempo": (20,999), "groove_amount": (0,1.31), "swing_amount": (0,1)}
        integers = {"signature_numerator", "signature_denominator", "root_note"}
        if not params or set(params) - bools - set(numbers) - integers:
            raise ValueError("Unknown or empty song settings; loop/warp and recording writes are not supported here")
        changes = []
        for key, value in params.items():
            try: getattr(self._song, key)
            except (AttributeError, RuntimeError): raise ValueError(key + " is unsupported on this host")
            if key in bools:
                if type(value) is not bool: raise ValueError(key + " must be boolean")
            elif key in numbers:
                value = finite_number(value, key, *numbers[key])
            else:
                value = strict_index(value, key)
                if key == "signature_numerator" and not 1 <= value <= 99: raise ValueError("Numerator must be 1..99")
                if key == "signature_denominator" and value not in (1,2,4,8,16): raise ValueError("Denominator must be 1,2,4,8 or 16")
                if key == "root_note" and value > 11: raise ValueError("root_note must be 0..11")
            changes.append((self._song, key, value))
        return self._transaction(changes, lambda: self._cmd_get_transport({}))

    def _cmd_jump_to_cue(self, params):
        cues = self._song.cue_points
        index = strict_index(params.get("cue_index"), "cue_index", len(cues))
        cue = cues[index]
        self._check_identity(cue, params.get("cue_id"), True)
        return self._set_current_song_time(cue.time)

    def _cmd_stop_all_clips(self, params):
        self._song.stop_all_clips()
        return {"stop_requested": True}

    def _cmd_back_to_arrangement(self, params):
        if not hasattr(self._song, "back_to_arranger"):
            raise ValueError("Use Live's Back to Arrangement button on this host")
        self._song.back_to_arranger = False
        return DeferredOperation(lambda: {"arrangement_active": True}
                                 if not self._song.back_to_arranger else _WAIT_FOR_TICK, max_ticks=20)

    def _set_current_song_time(self, time_val):
        value = finite_number(time_val, "time", 0, 1e9)
        if self._song.is_playing: raise ValueError("Stop playback before a verified playhead seek")
        return self._transaction([(self._song, "current_song_time", value)],
                                 lambda: {"time": float(self._song.current_song_time)})

    def _set_tempo(self, tempo):
        value = finite_number(tempo, "tempo", 20, 999)
        return self._transaction([(self._song, "tempo", value)], lambda: {"tempo": float(self._song.tempo)})

    def _check_launch(self):
        if getattr(self._song, "record_mode", False) or getattr(self._song, "session_record", False):
            raise ValueError("Turn off recording before launching playback.")

    def _start_playback(self):
        self._check_launch()
        self._song.start_playing()
        return DeferredOperation(lambda: {"is_playing": True} if self._song.is_playing else _WAIT_FOR_TICK, max_ticks=20)

    def _stop_playback(self):
        self._song.stop_playing()
        return DeferredOperation(lambda: {"is_playing": False} if not self._song.is_playing else _WAIT_FOR_TICK, max_ticks=20)


    def _cmd_get_tracks_overview(self, params):
        limit = strict_index(params.get("limit", 128), "limit")
        if not 1 <= limit <= 128: raise ValueError("limit must be 1..128")
        tracks = self._song.tracks
        result = []
        offset = strict_index(params.get("offset", 0), "offset")
        for i in range(offset, min(len(tracks), offset + limit)):
            track = tracks[i]
            slots = track.clip_slots
            result.append(self._target_record(track, track_index=i,
                type="audio" if track.has_audio_input else "midi" if track.has_midi_input else "other",
                clips=sum(1 for slot in slots[:128] if slot.has_clip), clips_truncated=len(slots)>128,
                devices=len(track.devices), mute=bool(track.mute), solo=bool(track.solo), arm=self._safe_arm(track)))
        return {"tempo": float(self._song.tempo), "track_count": len(tracks), "tracks": result, "truncated": len(tracks)>offset + limit}

    def _cmd_check_arrangement_sync(self, params):
        bar = finite_number(params.get("bar_beats", 4.0), "bar_beats", .001, 128)
        tracks = self._song.tracks
        state = {"bar_beats": bar, "tracks_with_clips": 0, "total_clips": 0, "off_grid": 0, "overlaps": 0, "gaps": 0,
                 "problems": [], "truncated": len(tracks)>128, "unavailable_tracks": []}
        iterator = iter(enumerate(tracks[:128]))
        deadline = _command_clock() + 5.0
        def finish():
            state["in_sync"] = None if state["truncated"] or state["unavailable_tracks"] else state["off_grid"] == 0 and state["overlaps"] == 0
            return state
        def step():
            if _command_clock() >= deadline:
                state["truncated"] = True; return finish()
            try: index, track = next(iterator)
            except StopIteration: return finish()
            try: collection = track.arrangement_clips
            except (AttributeError, RuntimeError):
                state["unavailable_tracks"].append(index); return _WAIT_FOR_TICK
            remaining = 1024 - state["total_clips"]
            if remaining <= 0:
                state["truncated"] = True; return finish()
            limit = min(128, remaining)
            if len(collection)>limit: state["truncated"] = True
            clips = sorted(collection[:limit], key=lambda clip: clip.start_time)
            if clips: state["tracks_with_clips"] += 1
            previous_end = None
            for clip in clips:
                start = finite_number(clip.start_time, "clip start")
                end = finite_number(clip.end_time, "clip end", start)
                state["total_clips"] += 1
                if abs(start/bar - round(start/bar)) > 1e-4:
                    state["off_grid"] += 1
                    if len(state["problems"])<20: state["problems"].append({"track_index":index,"clip":text_type(clip.name)[:256],"issue":"off_grid","start":start})
                if previous_end is not None:
                    delta=start-previous_end
                    if delta>1e-4: state["gaps"]+=1
                    elif delta < -1e-4:
                        state["overlaps"]+=1
                        if len(state["problems"])<20: state["problems"].append({"track_index":index,"clip":text_type(clip.name)[:256],"issue":"overlap","start":start})
                previous_end = end if previous_end is None else max(previous_end,end)
            return _WAIT_FOR_TICK
        return DeferredOperation(step, max_ticks=130)


    def _cmd_search_browser(self, params):
        from collections import deque

        query = params.get("query")
        if not isinstance(query, string_types) or not query.strip() or len(query) > 256:
            raise ValueError("query must be 1..256 characters")
        terms = query.lower().split()
        kind = params.get("kind")
        if kind is not None and kind not in ("device", "preset", "sample", "folder", "clip", "set", "other"):
            raise ValueError("Unknown browser item kind")
        max_results = strict_index(params.get("max_results", 20), "max_results")
        max_nodes = strict_index(params.get("max_nodes", 1500), "max_nodes")
        max_depth = strict_index(params.get("max_depth", 12), "max_depth")
        max_ms = finite_number(params.get("max_ms", 2000), "max_ms", 10, 5000)
        if not 1 <= max_results <= 100 or not 1 <= max_nodes <= 1500 or max_depth > 12:
            raise ValueError("Browser search limit out of range")
        category = params.get("category")
        if category is not None:
            if not isinstance(category, string_types) or not category.strip("/"):
                raise ValueError("Use a browser category or folder path")
            category = category.strip("/")
        if category and "/" in category:
            roots, unavailable = [(category, self._browser_path(category))], []
        else:
            roots, unavailable = self._browser_roots(category)

        # Check native devices before descending into their preset folders.
        # Each iterator opens lazily, in the display tick that consumes it.
        def children(item, parent_path, depth):
            for child in self._browser_children(item):
                yield child, parent_path + "/" + self._browser_text(child.name), depth + 1

        pending = deque([iter((item, name, 0) for name, item in roots)])
        state = {"visited": 0, "results": [], "reason": None}
        deadline = _command_clock() + max_ms / 1000.0

        def result(reason=None):
            reason = reason or state["reason"]
            return {"results": state["results"], "visited": state["visited"],
                    "truncated": reason is not None, "reason": reason,
                    "unavailable_categories": unavailable}

        def step():
            tick_deadline = _command_clock() + .005
            for _ in range(32):
                if _command_clock() >= deadline:
                    return result("time_limit")
                if _command_clock() >= tick_deadline:
                    return _WAIT_FOR_TICK
                if state["visited"] >= max_nodes:
                    return result("node_limit")
                if len(state["results"]) >= max_results:
                    return result("result_limit")
                if not pending:
                    return result()
                try:
                    item, path, depth = next(pending[0])
                except StopIteration:
                    pending.popleft()
                    continue
                except (AttributeError, RuntimeError):
                    pending.popleft()
                    state["reason"] = "unavailable_node"
                    continue
                state["visited"] += 1
                try:
                    name = self._browser_text(item.name).lower()
                    # "808 dusty kick" can match 808/Dusty/Kick 01. Require a
                    # name match as well to avoid returning every descendant.
                    location = path.lower()
                    if any(term in name for term in terms) and all(term in location or term in name for term in terms):
                        row = self._browser_record(item, path, kind)
                        if row is not None:
                            row["path"] = path
                            state["results"].append(row)
                    if depth >= max_depth:
                        state["reason"] = "depth_limit"
                    # Live 9.7.7 root query objects expose iter_children even
                    # when both is_folder and is_device are false.
                    elif depth == 0 or getattr(item, "is_folder", True) or getattr(item, "is_device", False):
                        pending.append(children(item, path, depth))
                except (AttributeError, RuntimeError):
                    state["reason"] = "unavailable_node"
            return _WAIT_FOR_TICK

        return DeferredOperation(step, max_ticks=100)

    def _check_note_target(self, clip, params, writing):
        # A note revision covers the tuples, not recording state or playback
        # markers. Check those again in the same Live callback as the write.
        length = params.get("zero_start_length")
        if writing or length is not None:
            if getattr(clip, "is_recording", False) or getattr(clip, "is_overdubbing", False):
                raise ValueError("Stop clip recording or overdubbing before editing notes")
        if length is not None:
            length = finite_number(length, "zero_start_length", 0.001, 65536)
            if getattr(clip, "loop_start", 0) or getattr(clip, "start_marker", 0):
                raise ValueError("Use a zero-start MIDI clip with both start and loop markers at zero")
            if (abs(clip.length - length) > 1e-6 or
                    abs(getattr(clip, "loop_end", length) - length) > 1e-6):
                raise ValueError("Clip length or loop changed. Preview again.")

    def _addressed_clip(self, params, writing=False):
        track, kind, index = self._resolve_track(params, writing)
        if kind != "track": raise ValueError("Clips require a regular track")
        location = params.get("location")
        if location not in ("session", "arrangement"):
            raise ValueError("An explicit location (session or arrangement) is required")
        clip_index = strict_index(params.get("clip_index"), "clip_index")
        if location == "session":
            slots = track.clip_slots
            slot = slots[strict_index(clip_index, "clip_index", len(slots))]
            self._check_identity(slot, params.get("slot_id"))
            if not slot.has_clip: raise ValueError("Session slot is empty")
            clip = slot.clip
        else:
            try: clips = track.arrangement_clips
            except (AttributeError, RuntimeError): raise ValueError("Arrangement addressing is unsupported on this host")
            clip = clips[strict_index(clip_index, "clip_index", len(clips))]
        self._check_identity(clip, params.get("clip_id"), writing)
        if not getattr(clip, "is_midi_clip", False): raise ValueError("Clip is not MIDI")
        self._checked_midi_clip_type_for_write(clip)
        self._check_note_target(clip, params, writing)
        return clip

    def _bounded_native_notes(self, clip):
        method = getattr(clip, "get_all_notes_extended", None)
        if not callable(method): raise ValueError("Stable note IDs are unsupported on this host")
        notes = method()
        if len(notes) > 10000: raise ValueError("Clip exceeds 10000-note limit")
        return notes

    def _native_note_dict(self, note):
        result = {"note_id": int(note.note_id)}
        for field in ("pitch", "start_time", "duration", "velocity", "mute", "probability", "velocity_deviation", "release_velocity"):
            if hasattr(note, field): result[field] = getattr(note, field)
        return result

    def _cmd_get_notes(self, params):
        clip = self._addressed_clip(params)
        track = self._song.tracks[params.get("track_index", 0)]
        result = self._target_record(clip, location=params["location"], clip_index=params["clip_index"],
                                     track_id=self._identity_for(track))
        result.update(loop_start=getattr(clip, "loop_start", 0), loop_end=getattr(clip, "loop_end", None))
        if callable(getattr(clip, "get_all_notes_extended", None)):
            notes = self._bounded_native_notes(clip)
            result.update(notes=[self._native_note_dict(n) for n in notes], count=len(notes))
        else:
            offset = strict_index(params.get("offset", 0), "offset")
            limit = strict_index(params.get("limit", 128), "limit")
            if not 1 <= limit <= 512:
                raise ValueError("limit must be 1..512")
            rows, revision = self._legacy_note_snapshot(clip)
            notes = [dict(zip(LEGACY_NOTE_FIELDS, row), note_id=i)
                     for i, row in enumerate(rows[offset:offset + limit], offset)]
            result.update(notes=notes, count=len(rows), revision=revision)
            if offset + limit < len(rows):
                result["next_offset"] = offset + limit
        return result

    def _legacy_note_snapshot(self, clip):
        # Live 9 lacks note IDs. An index is valid only against this exact
        # sequence of MIDI tuples. Read without changing the user's selection.
        import hashlib
        getter = getattr(clip, "get_notes", None)
        if not callable(getter):
            raise ValueError("This Live version does not expose MIDI note tuples")
        start, span = _note_window(clip)
        rows = getter(start, 0, span, 128)
        if len(rows) > 10000:
            raise ValueError("Clip exceeds 10000-note limit")
        rows = tuple(sorted(rows, key=lambda n: (n[1], n[0])))
        return rows, hashlib.sha256(repr(rows).encode("ascii")).hexdigest()[:24]

    def _modify_legacy_notes(self, clip, params, edits):
        # Never flatten expression or per-note metadata on newer hosts.
        methods = ("select_all_notes", "get_selected_notes", "replace_selected_notes", "deselect_all_notes")
        if (any(callable(getattr(clip, name, None)) for name in ("get_notes_extended", "add_new_notes", "get_all_notes_extended"))
                or not all(callable(getattr(clip, name, None)) for name in methods)):
            raise ValueError("Safe note edits are unsupported on this host. Use add_notes_to_clip for new notes.")
        before, revision = self._legacy_note_snapshot(clip)
        if params.get("revision") != revision:
            raise ValueError("Missing or stale note revision. Read get_notes again before editing.")
        after, seen = list(before), set()
        for edit in edits:
            if not isinstance(edit, dict):
                raise ValueError("Each note edit must be an object")
            nid = strict_index(edit.get("note_id"), "note_id", len(before))
            if nid in seen or len(edit) < 2:
                raise ValueError("Duplicate note_id or no changed fields")
            if set(edit) - set(LEGACY_NOTE_FIELDS) - {"note_id"}:
                raise ValueError("Live 9 supports pitch, start_time, duration, velocity and mute only")
            seen.add(nid)
            merged = dict(zip(LEGACY_NOTE_FIELDS, before[nid]))
            merged.update(edit)
            after[nid] = _legacy_note_tuple(normalize_note_specs([merged])[0])

        def selected():
            clip.select_all_notes()
            return sorted(clip.get_selected_notes())

        def matches(expected):
            actual = selected()
            return len(actual) == len(expected) and all(
                values_equal(a, b) for left, right in zip(actual, sorted(expected))
                for a, b in zip(left, right))

        # A clip can contain notes outside its markers. Never discard them
        # just because get_notes() did not return them in the visible range.
        try:
            if selected() != sorted(before):
                raise ValueError("Clip contains notes outside its markers or has changed. Check the full clip in Live.")
            try:
                clip.replace_selected_notes(tuple(after))
                if not matches(after):
                    raise ValueError("Note readback mismatch. Check for overlapping notes.")
            except Exception as error:
                restored = False
                try:
                    if not matches(before):
                        clip.replace_selected_notes(before)
                    restored = matches(before)
                except Exception:
                    pass
                message = "Original notes restored" if restored else "Restore failed. Check the clip in Live"
                raise CommandFailure("note_mutation_failed", "%s. %s" % (error, message),
                                     {"rollback_complete": restored})
        finally:
            clip.deselect_all_notes()
        return {"modified_count": len(seen), "clip_id": params["clip_id"], "verified": True}

    def _cmd_modify_notes(self, params):
        edits = params.get("notes")
        if not isinstance(edits, list) or not 1 <= len(edits) <= 10000:
            raise ValueError("notes must contain 1..10000 ID-addressed edits")
        clip = self._addressed_clip(params, True)
        apply = getattr(clip, "apply_note_modifications", None)
        if not callable(apply):
            return self._modify_legacy_notes(clip, params, edits)
        native = self._bounded_native_notes(clip)
        by_id = {int(note.note_id): note for note in native}
        if len(by_id) != len(native): raise ValueError("Host returned duplicate note IDs")
        before, requested, seen = {}, {}, set()
        fields = set(NOTE_DEFAULTS) | {"pitch"}
        for edit in edits:
            if not isinstance(edit, dict): raise ValueError("Each note edit must be an object")
            nid = strict_index(edit.get("note_id"), "note_id")
            if nid in seen or nid not in by_id: raise ValueError("Duplicate or stale note_id")
            seen.add(nid)
            if set(edit) - fields - {"note_id"}: raise ValueError("Unknown note field")
            note = by_id[nid]
            original = self._native_note_dict(note)
            merged = dict(original); merged.update(edit)
            normalized = normalize_note_specs([merged])[0]
            updates = {key: normalized[key] for key in edit if key != "note_id"}
            if not updates: raise ValueError("Note edit has no changed fields")
            if any(not hasattr(note, key) for key in updates): raise ValueError("Requested note field is unsupported")
            before[nid] = {key: original[key] for key in updates}
            requested[nid] = updates
        def write_values(vector, values):
            mapping = {int(n.note_id): n for n in vector}
            if any(nid not in mapping for nid in values): raise ValueError("Note ID disappeared before restore")
            for nid, updates in values.items():
                for key, value in updates.items(): setattr(mapping[nid], key, value)
            apply(vector)
        state = {"error": None, "restoring": False}
        try: write_values(native, requested)
        except Exception as error: state["error"] = error
        def verify(values):
            current = {int(n.note_id): n for n in self._bounded_native_notes(clip)}
            for nid, updates in values.items():
                if nid not in current: raise ValueError("Note ID disappeared")
                for key, value in updates.items():
                    if not values_equal(getattr(current[nid], key), value): raise ValueError("Note readback mismatch")
        def cleanup(failed):
            if failed and not state["restoring"]:
                write_values(self._bounded_native_notes(clip), before)
        def step():
            if state["restoring"]:
                try:
                    verify(before)
                except Exception as error:
                    raise CommandFailure("note_mutation_failed", text_type(state["error"]), {"rollback_complete": False, "rollback_error": error_text(error)})
                raise CommandFailure("note_mutation_failed", text_type(state["error"]), {"rollback_complete": True})
            try:
                if state["error"]: raise state["error"]
                verify(requested)
                return {"modified_ids": sorted(requested), "location": params["location"], "clip_id": self._identity_for(clip)}
            except Exception as error:
                state["error"] = error; state["restoring"] = True
                try: write_values(self._bounded_native_notes(clip), before)
                except Exception as restore_error:
                    raise CommandFailure("note_mutation_failed", error_text(error), {"rollback_complete": False, "rollback_error": error_text(restore_error)})
                return _WAIT_FOR_TICK
        return DeferredOperation(step, cleanup, max_ticks=4)


    def _resolve_device(self, params, writing=False):
        track, kind, index = self._resolve_track(params, writing)
        path = params.get("device_path", [params.get("device_index", 0)])
        if not isinstance(path, list) or not path or len(path) > 9 or len(path) % 2 == 0:
            raise ValueError("device_path must be an odd-length list of device/chain indices, at most 9")
        parent = track
        device = None
        for offset, value in enumerate(path):
            if offset % 2 == 0:
                devices = parent.devices
                device = devices[strict_index(value, "device_index", len(devices))]
            else:
                if not getattr(device, "can_have_chains", False): raise ValueError("Device has no chains")
                chains = device.chains
                parent = chains[strict_index(value, "chain_index", len(chains))]
        self._check_identity(device, params.get("device_id"), writing)
        expected = params.get("expected_class")
        if expected is not None and device.class_name != expected:
            raise CommandFailure("stale_target", "Device class changed")
        return track, device, path

    def _device_record(self, device, path, budget, depth=0):
        if budget[0] <= 0: return {"truncated": True}
        budget[0] -= 1
        result = self._target_record(device, device_path=path, class_name=text_type(device.class_name))
        parameters = device.parameters
        result["parameters"] = [dict(self._parameter_report(p), parameter_index=i, name=text_type(p.name),
            parameter_id=self._identity_for(p), is_enabled=bool(getattr(p, "is_enabled", True))) for i, p in enumerate(parameters[:128])]
        result["parameters_truncated"] = len(parameters) > 128
        result["can_have_chains"] = bool(getattr(device, "can_have_chains", False))
        if result["can_have_chains"]:
            chains = device.chains
            result["chains"] = []
            if depth < 4:
                for ci, chain in enumerate(chains[:32]):
                    if budget[0] <= 0: break
                    children = []
                    for di, child in enumerate(chain.devices[:128]):
                        if budget[0] <= 0: break
                        children.append(self._device_record(child, path + [ci, di], budget, depth + 1))
                    result["chains"].append(self._target_record(chain, chain_index=ci, devices=children))
            result["chains_truncated"] = len(chains) > len(result["chains"]) or budget[0] <= 0
        return result

    def _sound_page(self, params, items, matches=None):
        """Offsets always refer to Live indices, including on filtered pages."""
        offset = strict_index(params.get("offset", 0), "offset")
        limit = strict_index(params.get("limit", 12), "limit")
        if not 1 <= limit <= 64:
            raise ValueError("limit must be 1..64")
        query = params.get("query", "")
        if not isinstance(query, string_types) or len(query) > 128:
            raise ValueError("Use a search string of at most 128 characters")
        query = query.strip().lower()
        indices = []
        # Bound Live API calls even for a sparse search on a large plug-in.
        stop = min(len(items), offset + 128)
        while offset < stop and len(indices) < limit:
            if not query or (matches and matches(items[offset], query)):
                indices.append(offset)
            offset += 1
        result = {"count": len(items)}
        if offset < len(items):
            result["next_offset"] = offset
        return indices, result

    def _cmd_get_device_page(self, params):
        track, kind, index = self._resolve_track(params)
        path = params.get("path", [])
        if not isinstance(path, list) or len(path) > 8:
            raise ValueError("Use a container path with at most 8 indices")
        # Odd paths identify racks, even paths identify chains or the track.
        chains = len(path) % 2 == 1
        parent = track
        if path:
            rack_path = path if chains else path[:-1]
            _, rack, _ = self._resolve_device(dict(params, device_path=rack_path))
            if not getattr(rack, "can_have_chains", False):
                raise ValueError("This device has no chains")
            parent = rack if chains else rack.chains[strict_index(path[-1], "chain_index", len(rack.chains))]
        items = parent.chains if chains else parent.devices
        indices, result = self._sound_page(params, items)
        if chains:
            result["columns"] = "path,name,devices,mute,solo"
            result["chains"] = [[path + [i], text_type(items[i].name), len(items[i].devices),
                                 bool(items[i].mute), bool(items[i].solo)] for i in indices]
        else:
            result["columns"] = "path,name,class,parameters,chains"
            result["devices"] = [[path + [i], text_type(items[i].name), text_type(items[i].class_name),
                                  len(items[i].parameters), len(items[i].chains)
                                  if getattr(items[i], "can_have_chains", False) else 0] for i in indices]
        return result

    def _cmd_get_parameter_page(self, params):
        track, device, path = self._resolve_device(params)
        parameters = device.parameters
        def matches(param, query):
            return query in text_type(param.name).lower() or query in text_type(getattr(param, "original_name", "")).lower()
        indices, result = self._sound_page(params, parameters, matches)
        page = []
        for index in indices:
            param = parameters[index]
            entry = self._parameter_report(param)
            entry.update(index=index, name=text_type(param.name),
                         enabled=bool(getattr(param, "is_enabled", True)),
                         automation=int(getattr(param, "automation_state", 0)),
                         quantized=bool(getattr(param, "is_quantized", False)))
            if params.get("limit") == 1:
                entry["parameter_id"] = self._identity_for(param)
                if entry["quantized"]:
                    try:
                        labels = param.value_items
                        result["choices"] = [text_type(label) for label in labels[:32]]
                        if len(labels) > 32:
                            result["choices_truncated"] = True
                    except (AttributeError, RuntimeError):
                        pass
            page.append(entry)
        result.update(device=text_type(device.name), parameters=page, device_path=path,
                      track_id=self._identity_for(track), device_id=self._identity_for(device))
        return result

    def _cmd_get_device_chain(self, params):
        track, kind, index = self._resolve_track(params)
        budget = [128]
        devices = []
        for i, device in enumerate(track.devices[:128]):
            if budget[0] <= 0: break
            devices.append(self._device_record(device, [i], budget))
        return self._target_record(track, track_index=index, track_type=kind, devices=devices,
                                   truncated=budget[0] <= 0 or len(track.devices) > len(devices))

    def _parse_display(self, text):
        if not isinstance(text, string_types): raise ValueError("Display value must include explicit units")
        match = _fullmatch(r"\s*([-+]?(?:\d+(?:\.\d+)?|\.\d+))\s*(Hz|kHz|ms|s|dB|%|)\s*", text, re.I)
        if not match: raise ValueError("Unsupported or ambiguous display unit")
        number = finite_number(float(match.group(1)), "display")
        unit = match.group(2).lower()
        scale, canonical = {"khz": (1000, "hz"), "ms": (.001, "s")}.get(unit, (1, unit))
        return number * scale, canonical

    def _value_for_display(self, param, wanted):
        if getattr(param, "is_quantized", False):
            items = list(param.value_items)
            matches = [i for i, item in enumerate(items) if text_type(item) == wanted]
            if len(matches) != 1: raise ValueError("Quantized display value is missing or ambiguous")
            return finite_number(param.min + matches[0], "parameter", param.min, param.max)
        target, unit = self._parse_display(wanted)
        def read(value):
            number, found_unit = self._parse_display(text_type(param.str_for_value(value)))
            if found_unit != unit: raise ValueError("Display units do not match")
            return number
        low, high = float(param.min), float(param.max)
        samples = [read(low + (high - low) * i / 32.0) for i in range(33)]
        increasing = samples[-1] > samples[0]
        if samples[-1] == samples[0] or any((b < a if increasing else b > a) for a, b in zip(samples, samples[1:])):
            raise ValueError("Nonmonotonic or ambiguous display mapping")
        if not min(samples) <= target <= max(samples): raise ValueError("Display value outside supported range")
        for _ in range(48):
            middle = (low + high) / 2
            if (read(middle) < target) == increasing: low = middle
            else: high = middle
        value = (low + high) / 2
        if abs(read(value) - target) > max(1e-6, abs(target) * .001):
            raise ValueError("Display value cannot be resolved without ambiguity")
        return value

    def _check_sound_edit(self, track, clip=None):
        slot = getattr(track, "playing_slot_index", -1)
        playing = None
        if slot >= 0:
            slots = getattr(track, "clip_slots", ())
            if slot < len(slots) and slots[slot].has_clip:
                playing = slots[slot].clip
        if (getattr(self._song, "record_mode", False) or getattr(self._song, "session_record", False)
                or any(getattr(c, "is_recording", False) or getattr(c, "is_overdubbing", False)
                       for c in (clip, playing))):
            raise ValueError("Stop recording or overdubbing before changing the sound")
        if getattr(track, "is_frozen", False):
            raise ValueError("Unfreeze the track before editing its sound")

    def _checked_parameter_value(self, parameter, value, envelope=False):
        if not getattr(parameter, "is_enabled", True):
            raise ValueError("Parameter is disabled or mapped to a macro")
        if not envelope and int(getattr(parameter, "automation_state", 0)):
            raise ValueError("This control has automation. Inspect the envelope instead of overriding it.")
        value = finite_number(value, "parameter", parameter.min, parameter.max)
        if getattr(parameter, "is_quantized", False) and value != int(value):
            raise ValueError("Quantized value must be an integer")
        return value

    def _guard_control(self, parameter, expected, label="Controls"):
        # Preview carries Live's exact raw value. Readback tolerance applies only
        # after writing, when Live may have rounded or quantized a new value.
        if finite_number(parameter.value, "control") != finite_number(expected, "expected value"):
            raise CommandFailure("stale_target", label + " changed. Preview again.")

    def _cmd_set_device_patch(self, params):
        track, device, path = self._resolve_device(params, True)
        self._check_sound_edit(track)
        rows = params.get("changes")
        if not isinstance(rows, list) or not 1 <= len(rows) <= 32:
            raise ValueError("Supply 1..32 parameter changes")
        expected = params.get("expected_values")
        if "expected_values" in params and (not isinstance(expected, list) or len(expected) != len(rows)):
            raise ValueError("Supply one expected value per parameter change")
        changes, seen = [], set()
        parameters = device.parameters
        for position, row in enumerate(rows):
            if not isinstance(row, list) or len(row) != 3:
                raise ValueError("Use [parameter_index, exact_name, raw_value] rows")
            index = strict_index(row[0], "parameter_index", len(parameters))
            if index in seen:
                raise ValueError("Duplicate parameter index")
            seen.add(index)
            parameter = parameters[index]
            if text_type(parameter.name) != row[1]:
                raise CommandFailure("stale_target", "Parameter name changed. Read get_device_parameters again.")
            if expected is not None:
                self._guard_control(parameter, expected[position])
            changes.append((parameter, "value", self._checked_parameter_value(parameter, row[2])))
        return self._transaction(changes, lambda: {"device_path": path, "verified": len(changes)})

    def _cmd_set_device_parameter_value(self, params):
        if set(params) - {"track_index", "track_type", "target_id", "expected_track_name", "device_path", "device_index", "device_id", "expected_class", "parameter_index", "parameter_id", "value", "display_value", "expected_value"}:
            raise ValueError("Unknown device edit field")
        track, device, path = self._resolve_device(params, True)
        self._check_sound_edit(track)
        parameters = device.parameters
        index = strict_index(params.get("parameter_index"), "parameter_index", len(parameters))
        parameter = parameters[index]
        self._check_identity(parameter, params.get("parameter_id"), True)
        if "expected_value" in params:
            self._guard_control(parameter, params["expected_value"])
        if ("value" in params) == ("display_value" in params): raise ValueError("Give exactly one of value or display_value")
        value = params["value"] if "value" in params else self._value_for_display(parameter, params["display_value"])
        value = self._checked_parameter_value(parameter, value)
        return self._transaction([(parameter, "value", value)], lambda: self._parameter_report(parameter))

    def _plugin_presets(self, device):
        try:
            programs = device.presets
            selected = int(device.selected_preset_index)
        except (AttributeError, RuntimeError, TypeError):
            programs = None
        if not programs:
            raise CommandFailure("unsupported", "No exposed plug-in programs. Browse Live presets or edit exposed parameters.")
        return programs, selected

    def _cmd_get_plugin_presets(self, params):
        track, device, path = self._resolve_device(params)
        programs, selected = self._plugin_presets(device)
        indices, result = self._sound_page(params, programs, lambda name, query: query in text_type(name).lower())
        result.update(device=text_type(device.name), selected=selected,
                      presets=[[i, text_type(programs[i])] for i in indices],
                      edit_key=[self._identity_for(track), self._identity_for(device), selected])
        return result

    def _cmd_set_plugin_preset(self, params):
        track, device, path = self._resolve_device(params, True)
        self._check_sound_edit(track)
        programs, selected = self._plugin_presets(device)
        index = strict_index(params.get("preset_index"), "preset_index", len(programs))
        name = text_type(programs[index])
        if selected != params.get("expected_index") or name != params.get("preset_name"):
            raise CommandFailure("stale_target", "Preset changed. Read plugin_presets again.")
        if params.get("replace_patch") is not True:
            raise ValueError("Changing programs replaces the current patch. Confirm replace_patch first.")
        if selected == index:
            return {"selected": index, "name": name, "changed": False}
        # Restoring the old program number cannot restore an edited patch.
        # Report uncertainty instead of making a second destructive write.
        def verify():
            try:
                if int(device.selected_preset_index) == index:
                    return {"selected": index, "name": name, "changed": True}
            except Exception as error:
                raise CommandFailure("preset_unknown", "Inspect the plug-in before retrying: " + error_text(error))
            return _WAIT_FOR_TICK
        try:
            device.selected_preset_index = index
        except Exception as error:
            raise CommandFailure("preset_unknown", "Inspect the plug-in before retrying: " + error_text(error))
        return DeferredOperation(verify, max_ticks=10)

    def _send_return_id(self, index):
        returns = getattr(self._song, "return_tracks", ())
        if 0 <= index < len(returns):
            return self._identity_for(returns[index])

    def _guard_send_return(self, index, expected):
        # Reordering returns can redirect a send without replacing its parameter.
        if not isinstance(expected, string_types) or not expected:
            raise CommandFailure("identity_required", "Read the send destination before editing")
        if self._send_return_id(index) != expected:
            raise CommandFailure("stale_target", "Return tracks changed. Preview again.")

    def _session_envelope(self, params, writing=False):
        if params.get("track_type", "track") != "track":
            raise ValueError("Session envelopes require a regular track")
        if params.get("device_path") == []:
            # Keep a stable public mapping independent of Live's internal
            # mixer parameter order. Sends follow their return-track order.
            track, _, _ = self._resolve_track(params, writing)
            device = getattr(track, "mixer_device", None)
            if device is None:
                raise CommandFailure("unsupported", "This track has no mixer for clip automation")
            self._check_identity(device, params.get("device_id"), writing)
            parameters = (device.volume, device.panning) + tuple(getattr(device, "sends", ()))
        else:
            track, device, _ = self._resolve_device(params, writing)
            parameters = device.parameters
        slots = track.clip_slots
        slot = slots[strict_index(params.get("clip_index"), "clip_index", len(slots))]
        self._check_identity(slot, params.get("slot_id"), "slot_id" in params)
        if not slot.has_clip:
            raise ValueError("Session slot is empty")
        clip = slot.clip
        self._check_identity(clip, params.get("clip_id"), writing)
        if getattr(clip, "is_audio_clip", False) and not getattr(clip, "warping", False):
            raise ValueError("Use a MIDI or warped audio clip for beat-based automation")
        index = strict_index(params.get("parameter_index"), "parameter_index", len(parameters))
        if "expected_return_id" in params:
            if params.get("device_path") != [] or index < 2:
                raise ValueError("A return identity is valid only for mixer sends")
            self._guard_send_return(index - 2, params["expected_return_id"])
        param = parameters[index]
        self._check_identity(param, params.get("parameter_id"), writing)
        if writing:
            self._check_sound_edit(track, clip)
            self._guard_clip_content(clip, params)
        if getattr(clip, "looping", True):
            start, end = clip.loop_start, clip.loop_end
        else:
            start, end = clip.start_marker, clip.end_marker
        start, end = finite_number(start, "start"), finite_number(end, "end")
        if end <= start:
            raise ValueError("Clip has no playable beat range")
        try:
            envelope = clip.automation_envelope(param)
        except (AttributeError, RuntimeError):
            envelope = None
        if not callable(getattr(envelope, "value_at_time", None)):
            raise CommandFailure("unsupported", "Live exposes no envelope here. Select an automatable parameter or create its envelope in Live first.")
        state = int(getattr(param, "automation_state", 0))
        # Live 9 reports whether *any* envelope exists, not all breakpoints
        # on this control. Never assume sampled flat regions are empty.
        existing = bool(getattr(clip, "has_envelopes", True) or state)
        if writing:
            if not callable(getattr(envelope, "insert_step", None)):
                raise CommandFailure("unsupported", "Live allows reading this envelope only")
            if state == 2:
                raise ValueError("Automation overridden. Review it and re-enable in Live before editing.")
            if existing and params.get("overwrite") is not True:
                raise ValueError("Automation may already exist. Confirm overwrite for the inserted steps.")
        return track, device, clip, param, envelope, start, end, existing

    def _cmd_get_clip_automation(self, params):
        track, device, clip, param, envelope, start, end, existing = self._session_envelope(params)
        beats = params.get("beats", [start])
        if not isinstance(beats, list) or not 1 <= len(beats) <= 64:
            raise ValueError("Supply 1..64 sample beats")
        beats = [finite_number(beat, "beat", start, end) for beat in beats]
        result = {"parameter": text_type(param.name), "range": [float(param.min), float(param.max)],
                "quantized": bool(getattr(param, "is_quantized", False)), "beats": [start, end],
                "automation": int(getattr(param, "automation_state", 0)), "overwrite_required": existing,
                "samples": [[beat, finite_number(envelope.value_at_time(beat), "sample")] for beat in beats],
                "edit_key": [self._identity_for(obj) for obj in (track, device, clip, param)]}
        if params.get("with_status"):
            result["enabled"] = bool(getattr(param, "is_enabled", True))
            if params.get("device_path") == [] and params["parameter_index"] >= 2:
                result["return_id"] = self._send_return_id(params["parameter_index"] - 2)
        return result

    def _cmd_write_clip_automation(self, params):
        if params.get("device_path") == []:
            self._check_safety("write_clip_automation", category="mixer")
        track, device, clip, param, envelope, start, end, existing = self._session_envelope(params, True)
        if "expected_samples" in params:
            samples = params["expected_samples"]
            if not isinstance(samples, list) or not 1 <= len(samples) <= 64:
                raise ValueError("Supply 1..64 expected envelope samples")
            for row in samples:
                if not isinstance(row, list) or len(row) != 2:
                    raise ValueError("Use [beat, value] samples")
                value = envelope.value_at_time(finite_number(row[0], "beat", start, end))
                if not values_equal(value, finite_number(row[1], "expected sample")):
                    raise CommandFailure("stale_target", "Envelope changed. Preview again.")
        rows = params.get("steps")
        if not isinstance(rows, list) or not 1 <= len(rows) <= 32:
            raise ValueError("Supply 1..32 automation steps")
        steps, previous_end = [], start
        for row in rows:
            if not isinstance(row, list) or len(row) != 3:
                raise ValueError("Use [start_beat, duration, raw_value] rows")
            beat = finite_number(row[0], "start_beat", start, end)
            length = finite_number(row[1], "duration")
            if beat < previous_end - 1e-9 or length <= 0 or beat + length > end + 1e-9:
                raise ValueError("Use ordered non-overlapping positive steps inside the clip range")
            steps.append((beat, length, self._checked_parameter_value(param, row[2], envelope=True)))
            previous_end = beat + length
        completed = 0
        def failure(error):
            # insert_step cannot reconstruct displaced curves. Never clear
            # the envelope or invoke a global undo to simulate rollback.
            return CommandFailure("automation_uncertain", "Inspect the envelope before retrying: " + error_text(error),
                                  {"inserts_completed": completed, "rollback_complete": False})
        def verify():
            try:
                for beat, length, expected in steps:
                    if not values_equal(envelope.value_at_time(beat + length / 2.0), expected):
                        raise ValueError("Step midpoint readback mismatch at beat " + text_type(beat))
                return {"clip_index": params["clip_index"], "parameter_index": params["parameter_index"],
                        "verified_midpoints": len(steps)}
            except Exception as error:
                raise failure(error)
        try:
            for step in steps:
                envelope.insert_step(*step)
                completed += 1
        except Exception as error:
            raise failure(error)
        return DeferredOperation(verify, max_ticks=2)

    def _cmd_get_rack(self, params):
        _, rack, path = self._resolve_device(params)
        if not getattr(rack, "can_have_chains", False): raise ValueError("Selected device is not a rack")
        return self._device_record(rack, path, [128])

    def _resolve_chain(self, params, writing=False):
        track, rack, path = self._resolve_device(params, writing)
        if not getattr(rack, "can_have_chains", False):
            raise ValueError("Selected device is not a rack")
        index = strict_index(params.get("chain_index"), "chain_index", len(rack.chains))
        chain = rack.chains[index]
        self._check_identity(chain, params.get("chain_id"), writing)
        return track, rack, chain, index

    def _chain_mix(self, chain, index):
        record = self._target_record(chain, chain_index=index, mute=bool(chain.mute), solo=bool(chain.solo))
        for key in ("volume", "panning"):
            control = getattr(getattr(chain, "mixer_device", None), key, None)
            if control is not None:
                record[key] = finite_number(control.value, key)
        return record

    def _cmd_get_rack_chain(self, params):
        track, rack, chain, index = self._resolve_chain(params)
        result = self._chain_mix(chain, index)
        result.update(track_id=self._identity_for(track), device_id=self._identity_for(rack))
        return result

    def _cmd_set_rack_chain(self, params):
        if set(params) - {"track_index", "track_type", "target_id", "expected_track_name", "device_path", "device_index", "device_id", "expected_class", "chain_index", "chain_id", "mute", "solo", "volume", "panning"}:
            raise ValueError("Unknown device edit field")
        track, rack, chain, index = self._resolve_chain(params, True)
        self._check_sound_edit(track)
        changes = []
        for key in ("mute", "solo"):
            if key in params:
                if type(params[key]) is not bool: raise ValueError(key + " must be boolean")
                changes.append((chain, key, params[key]))
        for key in ("volume", "panning"):
            if key in params:
                p = getattr(getattr(chain, "mixer_device", None), key, None)
                if p is None:
                    raise ValueError("This chain does not expose " + key)
                changes.append((p, "value", self._checked_parameter_value(p, params[key])))
        if not changes: raise ValueError("No rack chain change requested")
        return self._transaction(changes, lambda: self._chain_mix(chain, index))

    def _cmd_get_drum_pads(self, params):
        from itertools import islice

        _, rack, path = self._resolve_device(params)
        offset = strict_index(params.get("offset", 0), "offset")
        limit = strict_index(params.get("limit", 24), "limit")
        if offset > 127 or not 1 <= limit <= 64:
            raise ValueError("Use a populated pad offset 0..127 and limit 1..64")
        try:
            pads = rack.drum_pads if getattr(rack, "can_have_drum_pads", True) else None
        except (AttributeError, RuntimeError):
            pads = None
        if pads is None:
            raise ValueError("Select a Drum Rack. This device exposes no drum pads")
        # The pad's note is authoritative, not its position on the controller.
        # Its chains may also be out of order relative to the rack's chains.
        chains = list(islice(getattr(rack, "chains", ()), 128))
        rows, count = [], 0
        for pad in islice(pads, 128):
            layers = pad.chains
            if not layers:
                continue
            count += 1
            if count <= offset or len(rows) >= limit:
                continue
            indices = [next((i for i, c in enumerate(chains) if same_live_object(c, layer)), None)
                       for layer in islice(layers, 8)]
            rows.append({"note": int(pad.note), "name": self._browser_text(pad.name),
                         "chains": indices, "layers": len(layers), "mute": getattr(pad, "mute", None),
                         "solo": getattr(pad, "solo", None), "choke_group": getattr(pad, "choke_group", None)})
        return {"name": self._browser_text(rack.name), "device_path": path, "pads": rows, "count": count,
                "next_offset": offset + limit if offset + limit < count else None}

    def _cmd_get_simpler(self, params):
        track, dev, path = self._resolve_device(params)
        if getattr(dev, "class_name", "") != "OriginalSimpler": raise ValueError("Selected device is not Simpler")
        out = self._target_record(dev, track_id=self._identity_for(track), device_path=path)
        for key in ("voices", "retrigger", "playback_mode", "slicing_playback_mode"):
            try:
                value = getattr(dev, key)
                out[key] = bool(value) if key == "retrigger" else int(value)
                choices = getattr(type(value), "values", None)
                if isinstance(choices, dict) and len(choices) <= 8:
                    out[key + "_choices"] = dict((int(n), text_type(v)) for n, v in choices.items())
            except (AttributeError, RuntimeError, TypeError, ValueError):
                pass
        try:
            sample = dev.sample
        except (AttributeError, RuntimeError):
            out["sample_unavailable"] = True
            return out
        out["sample"] = None
        if sample is not None:
            info = {}
            for key, convert in (("length", int), ("sample_rate", int), ("start_marker", int),
                                 ("end_marker", int), ("warping", bool), ("slices", len)):
                try:
                    info["slice_count" if key == "slices" else key] = convert(getattr(sample, key))
                except (AttributeError, RuntimeError, TypeError, ValueError):
                    pass
            try:
                info["name"] = self._browser_text(sample.file_path).replace("\\", "/").split("/")[-1]
            except (AttributeError, RuntimeError):
                pass
            out["sample"] = info
        return out

    def _cmd_edit_simpler(self, params):
        track, dev, path = self._resolve_device(params, True)
        self._check_sound_edit(track)
        if getattr(dev, "class_name", "") != "OriginalSimpler": raise ValueError("Selected device is not Simpler")
        selector_keys = {"track_index", "track_type", "target_id", "device_path", "device_index", "device_id", "expected_class"}
        controls = {"voices", "retrigger", "playback_mode", "slicing_playback_mode"}
        if set(params) - selector_keys - controls:
            raise ValueError("Unsupported Simpler edit. Change the sample or warp settings in Live")
        changes = []
        for key in ("playback_mode", "slicing_playback_mode", "voices", "retrigger"):
            if key not in params:
                continue
            try:
                current = getattr(dev, key)
            except (AttributeError, RuntimeError):
                raise ValueError(key + " is unavailable on this Simpler version or mode")
            if key == "retrigger":
                value = params[key]
                if type(value) is not bool: raise ValueError("retrigger must be boolean")
            else:
                low, high = (1, 32) if key == "voices" else (0, 2)
                value = strict_index(params[key], key)
                if not low <= value <= high: raise ValueError(key + " out of range")
                choices = getattr(type(current), "values", None)
                if isinstance(choices, dict):
                    if value not in choices: raise ValueError(key + " choice unavailable")
                    value = choices[value]
            changes.append((dev, key, value))
        if not changes: raise ValueError("No Simpler change requested")
        return self._transaction(changes, lambda: self._cmd_get_simpler(params))


    def _cmd_get_structure(self, params):
        limit = strict_index(params.get("limit", 128), "limit")
        if not 1 <= limit <= 128:
            raise ValueError("limit must be 1..128")
        tracks, scenes = list(self._song.tracks), list(self._song.scenes)
        return {"tracks": [self._target_record(t, track_index=i, track_type="track") for i, t in enumerate(tracks[:limit])],
                "scenes": [self._target_record(s, scene_index=i) for i, s in enumerate(scenes[:limit])],
                "truncated": len(tracks) > limit or len(scenes) > limit}

    def _cmd_get_scenes(self, params):
        scenes = self._song.scenes
        offset = strict_index(params.get("offset", 0), "offset")
        limit = strict_index(params.get("limit", 16), "limit")
        if not 1 <= limit <= 64:
            raise ValueError("limit must be 1..64")
        end = min(len(scenes), offset + limit)
        return {"count": len(scenes), "next_offset": end if end < len(scenes) else None,
                "scenes": [self._target_record(scenes[i], scene_index=i) for i in range(offset, end)]}

    def _cmd_fire_scene(self, params):
        scene, index = self._resolve_scene(params)
        self._check_launch()
        for track in self._song.tracks:
            if self._safe_arm(track) or (getattr(track, "can_be_armed", False) and getattr(track, "implicit_arm", False)):
                raise ValueError("Disarm tracks before launching a scene to prevent recording.")
        if not callable(getattr(scene, "fire", None)):
            raise ValueError("Scene launch unavailable. Launch individual clips instead.")
        scene.fire(False, False)
        return {"requested": "fire_scene", "scene_index": index}

    def _resolve_scene(self, params):
        scenes = self._song.scenes
        index = strict_index(params.get("scene_index"), "scene_index", len(scenes))
        scene = scenes[index]
        self._check_identity(scene, params.get("scene_id"), True)
        return scene, index

    def _owned_track_cleanup(self, track):
        matches = [i for i, current in enumerate(self._song.tracks) if same_live_object(current, track)]
        if len(matches) == 1:
            self._song.delete_track(matches[0])
        elif matches:
            raise CommandFailure("cleanup_failed", "Owned track identity is ambiguous")

    def _create_owned(self, collection, create, remove):
        before = list(collection())
        try:
            create()
        except Exception as error:
            fresh = [obj for obj in collection() if not any(same_live_object(obj, old) for old in before)]
            details = {"rollback_requested": False, "rollback_complete": not fresh}
            if len(fresh) == 1:
                try:
                    remove(fresh[0])
                    details["rollback_requested"] = True
                    details["rollback_complete"] = not any(same_live_object(fresh[0], obj) for obj in collection())
                except Exception as cleanup_error:
                    details["cleanup_error"] = error_text(cleanup_error)
            raise CommandFailure("create_failed", error_text(error), details)
        fresh = [obj for obj in collection() if not any(same_live_object(obj, old) for old in before)]
        if len(fresh) != 1:
            raise CommandFailure("ownership_unknown", "Cannot identify created object; inspect the set before retrying")
        return fresh[0]

    def _cmd_edit_structure(self, params):
        action = params.get("action")
        actions = {"create_track", "create_scene", "duplicate_track", "duplicate_scene", "duplicate_clip", "delete_track", "delete_scene", "delete_clip", "rename_track", "rename_scene", "rename_clip"}
        if action not in actions:
            raise ValueError("Unsupported structural action")
        if set(params) - {"action", "track_index", "track_type", "target_id", "expected_track_name", "scene_index", "scene_id", "clip_index", "clip_id", "destination_index", "destination_slot_id", "kind", "name", "clip_length", "expected_track_count"}:
            raise ValueError("Unknown structural field")
        self._check_safety("edit_structure", category="delete" if action.startswith("delete_") else "structure" if action.startswith(("create_", "duplicate_")) else "edit")
        name = params.get("name")
        if name is not None and (not isinstance(name, string_types) or len(name) > 256):
            raise ValueError("name must be a string of at most 256 characters")
        if action.startswith("rename_") and name is None:
            raise ValueError("name is required")
        if action == "create_track":
            if ("expected_track_count" in params and
                    strict_index(params["expected_track_count"], "expected_track_count") != len(self._song.tracks)):
                raise CommandFailure("stale_target", "Track count changed. Preview again.")
            kind = params.get("kind", "midi")
            if kind not in ("midi", "audio"):
                raise ValueError("kind must be midi or audio")
            length = finite_number(params["clip_length"], "clip_length", .001, 65536) if "clip_length" in params else None
            if length is not None and (kind != "midi" or not self._song.scenes):
                raise ValueError("Compound clip creation needs a MIDI track and an existing scene")
            track = self._create_owned(lambda: self._song.tracks,
                lambda: getattr(self._song, "create_" + kind + "_track")(-1), self._owned_track_cleanup)
            try:
                if name is not None: track.name = name
                if length is not None:
                    if track.clip_slots[0].has_clip: raise ValueError("New track slot unexpectedly occupied")
                    track.clip_slots[0].create_clip(length)
            except Exception as error:
                try:
                    self._owned_track_cleanup(track)
                except Exception as cleanup_error:
                    raise CommandFailure("compound_create_failed", error_text(error), {"rollback_complete": False, "cleanup_error": error_text(cleanup_error)})
                raise CommandFailure("compound_create_failed", error_text(error), {"rollback_requested": True})
            def report():
                index = next((i for i, current in enumerate(self._song.tracks) if same_live_object(current, track)), None)
                if index is None: raise CommandFailure("stale_target", "Created track disappeared")
                return self._target_record(track, track_index=index, track_type="track")
            return DeferredOperation(report, lambda failed: self._owned_track_cleanup(track) if failed else None)
        if action in ("create_scene", "duplicate_scene", "delete_scene", "rename_scene"):
            if action != "create_scene": scene, index = self._resolve_scene(params)
            if action == "rename_scene":
                return self._transaction([(scene, "name", name)], lambda: self._target_record(scene, scene_index=index))
            if action == "delete_scene":
                self._song.delete_scene(index)
                def deleted():
                    if any(same_live_object(scene, current) for current in self._song.scenes):
                        raise CommandFailure("delete_unverified", "Scene deletion not observed; do not automatically retry")
                    return {"deleted": True}
                return DeferredOperation(deleted)
            def remove_scene(owned):
                matches = [i for i, scene in enumerate(self._song.scenes) if same_live_object(scene, owned)]
                if len(matches) == 1: self._song.delete_scene(matches[0])
            owned = self._create_owned(lambda: self._song.scenes,
                lambda: self._song.create_scene(-1) if action == "create_scene" else self._song.duplicate_scene(index), remove_scene)
            def cleanup(failed):
                if failed:
                    matches = [i for i, s in enumerate(self._song.scenes) if same_live_object(s, owned)]
                    if len(matches) == 1: self._song.delete_scene(matches[0])
            try:
                if name is not None: owned.name = name
            except Exception:
                cleanup(True)
                raise
            return DeferredOperation(lambda: self._target_record(owned, scene_index=next(i for i, s in enumerate(self._song.scenes) if same_live_object(s, owned))), cleanup)
        track, kind, index = self._resolve_track(params, True)
        if kind != "track": raise ValueError("Structural edits require a regular track")
        if action == "rename_track":
            return self._transaction([(track, "name", name)], lambda: self._target_record(track, track_index=index))
        if action == "delete_track":
            self._song.delete_track(index)
            def deleted():
                if any(same_live_object(track, current) for current in self._song.tracks):
                    raise CommandFailure("delete_unverified", "Track deletion not observed; do not automatically retry")
                return {"deleted": True}
            return DeferredOperation(deleted)
        if action == "duplicate_track":
            owned = self._create_owned(lambda: self._song.tracks,
                lambda: self._song.duplicate_track(index), self._owned_track_cleanup)
            return DeferredOperation(lambda: self._target_record(owned, track_index=next(i for i, t in enumerate(self._song.tracks) if same_live_object(t, owned))), lambda failed: self._owned_track_cleanup(owned) if failed else None)
        slots = track.clip_slots
        slot = slots[strict_index(params.get("clip_index"), "clip_index", len(slots))]
        if not slot.has_clip: raise ValueError("Source clip slot is empty")
        clip = slot.clip
        self._check_identity(clip, params.get("clip_id"), True)
        if action == "rename_clip":
            return self._transaction([(clip, "name", name)], lambda: self._target_record(clip))
        if action == "delete_clip":
            slot.delete_clip()
            def deleted():
                if slot.has_clip: raise CommandFailure("delete_unverified", "Clip slot is still occupied")
                return {"deleted": True}
            return DeferredOperation(deleted)
        dest = slots[strict_index(params.get("destination_index"), "destination_index", len(slots))]
        self._check_identity(dest, params.get("destination_slot_id"), True)
        if dest.has_clip: raise ValueError("Destination clip slot is occupied")
        owned = self._create_owned(lambda: [dest.clip] if dest.has_clip else [],
            lambda: slot.duplicate_clip_to(dest),
            lambda obj: dest.delete_clip() if dest.has_clip and same_live_object(dest.clip, obj) else None)
        def cleanup(failed):
            if failed and dest.has_clip and same_live_object(dest.clip, owned): dest.delete_clip()
        return DeferredOperation(lambda: self._target_record(owned), cleanup)


    def _routing_field(self, track, key):
        attr = dict(ROUTING_FIELDS)[key]
        try:
            current = getattr(track, attr)
            choices = getattr(track, "available_" + attr + "s")
        except (AttributeError, RuntimeError):
            # Live 9 exposes exact display strings, including sub-routings.
            direction, part = key.split("_")
            base = direction + ("_sub_routing" if part == "channel" else "_routing")
            attr = "current_" + base
            current = getattr(track, attr)
            choices = getattr(track, base + "s")
        if len(choices) > 256:
            raise ValueError("Too many routing choices")
        return attr, current, list(choices)

    def _routing_label(self, value):
        return text_type(getattr(value, "display_name", value))

    def _routing_record(self, track, kind, index):
        result = self._target_record(track, track_type=kind, track_index=index)
        for key, attr in ROUTING_FIELDS:
            try:
                attr, current, options = self._routing_field(track, key)
                result[key] = self._routing_label(current)
                result["available_" + key] = [self._routing_label(option) for option in options]
            except (AttributeError, RuntimeError, ValueError) as error:
                result[key] = None
                result.setdefault("unavailable", {})[key] = error_text(error)
        return result

    def _cmd_get_track_routing(self, params):
        return self._routing_record(*self._resolve_track(params))

    def _routing_choice(self, wanted, options):
        if not isinstance(wanted, string_types):
            raise ValueError("Routing choices must be exact display-name strings")
        matches = [choice for choice in options if self._routing_label(choice) == wanted]
        if len(matches) != 1:
            raise ValueError("Routing choice is missing or ambiguous; use the current available list")
        return matches[0]

    def _cmd_set_track_routing(self, params):
        fields = dict(ROUTING_FIELDS)
        if set(params) - set(fields) - {"track_index", "track_type", "target_id", "expected_track_name", "expected_type"}:
            raise ValueError("Unknown routing field")
        track, kind, index = self._resolve_track(params, True)
        if (getattr(self._song, "is_playing", False) or getattr(self._song, "record_mode", False)
                or getattr(self._song, "session_record", False) or self._safe_arm(track)
                or (getattr(track, "can_be_armed", False) and getattr(track, "implicit_arm", False))):
            raise ValueError("Stop playback and recording, and disarm this track before changing routing.")
        changes = []
        restore = []
        for direction in ("input", "output"):
            type_key, channel_key = direction + "_type", direction + "_channel"
            if type_key not in params and channel_key not in params:
                continue
            try:
                type_attr, old_type, types = self._routing_field(track, type_key)
                channel_attr, old_channel, channels = self._routing_field(track, channel_key)
            except (AttributeError, RuntimeError):
                raise ValueError(direction + " routing is unavailable on this track.")
            if "expected_type" in params and params["expected_type"] != self._routing_label(old_type):
                raise CommandFailure("stale_target", "Routing type changed. Read routing again.")
            restore.extend([(track, type_attr, old_type), (track, channel_attr, old_channel)])
            new_type = old_type
            if type_key in params:
                new_type = self._routing_choice(params[type_key], types)
                changes.append((track, type_attr, new_type))
            if channel_key in params:
                if not same_live_object(new_type, old_type):
                    raise ValueError("Change routing type first, then read its channels before selecting a channel")
                changes.append((track, channel_attr, self._routing_choice(params[channel_key], channels)))
        if not changes:
            raise ValueError("No routing change requested")
        return self._transaction(changes, lambda: self._routing_record(track, kind, index), restore_changes=restore)


    def _parameter_report(self, param, unit=None):
        value = finite_number(param.value, "parameter value")
        display = text_type(param.str_for_value(value)) if callable(getattr(param, "str_for_value", None)) else text_type(param)
        out = {"value": value, "min": float(param.min), "max": float(param.max), "display": display}
        if unit == "dB":
            match = _fullmatch(r"\s*(-?inf|[-+]?\d+(?:\.\d+)?)\s*dB\s*", display, re.I)
            if match:
                db = float(match.group(1))
                out.update({"db": db if _is_finite(db) else None, "silence": db == float("-inf")})
        elif unit == "pan":
            match = _fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([LR])\s*", display, re.I)
            if match:
                out["pan_percent"] = float(match.group(1)) * (-1 if match.group(2).upper() == "L" else 1)
        return out

    def _value_for_db(self, param, requested):
        lo, hi = float(param.min), float(param.max)
        if requested in ("-inf", "silence"):
            return lo
        if not callable(getattr(param, "str_for_value", None)):
            raise ValueError("This host cannot convert dB. Set volume in parameter units instead.")
        wanted = finite_number(requested, "volume_db")
        def read(value):
            text = text_type(param.str_for_value(value))
            match = _fullmatch(r"\s*(-?inf|[-+]?\d+(?:\.\d+)?)\s*dB\s*", text, re.I)
            if not match:
                raise ValueError("Parameter does not expose an unambiguous dB display")
            return float(match.group(1))
        samples = [read(lo + (hi - lo) * i / 16.0) for i in range(17)]
        if any(math.isnan(v) for v in samples) or any(a > b for a, b in zip(samples, samples[1:])):
            raise ValueError("Nonmonotonic dB display mapping")
        if wanted < samples[0] or wanted > samples[-1]:
            raise ValueError("Requested dB is outside parameter range")
        for _ in range(40):
            mid = (lo + hi) / 2.0
            if read(mid) < wanted:
                lo = mid
            else:
                hi = mid
        return hi

    def _mixer_record(self, track, kind, index):
        mixer = track.mixer_device
        out = self._target_record(track, track_type=kind, track_index=index,
            volume=self._parameter_report(mixer.volume, "dB"), panning=self._parameter_report(mixer.panning, "pan"))
        out["sends"] = [dict(self._parameter_report(p, "dB"), send_index=i) for i, p in enumerate(getattr(mixer, "sends", ()))] if kind != "master" else []
        if kind != "master":
            out.update({"mute": bool(track.mute), "solo": bool(track.solo), "arm": self._safe_arm(track)})
        return out

    def _cmd_get_mixer_state(self, params):
        track, kind, index = self._resolve_track(params)
        result = self._mixer_record(track, kind, index)
        if params.get("with_return_ids"):
            for row in result["sends"]:
                row["return_id"] = self._send_return_id(row["send_index"])
        return result

    def _guard_mixer(self, track, params, sends):
        if "expected_return_ids" in params:
            targets = params["expected_return_ids"]
            if not isinstance(targets, dict) or set(targets) != set(sends):
                raise ValueError("Supply a return identity for every changed send")
            for key, token in targets.items():
                self._guard_send_return(int(key), token)
        if "expected_mixer" not in params:
            return
        before = params["expected_mixer"]
        fields = set(params) & {"volume", "panning", "sends", "mute", "solo", "arm"}
        if "volume_db" in params:
            fields.add("volume")
        if not isinstance(before, dict) or set(before) != fields:
            raise ValueError("Supply prior raw values for every changed mixer field")
        mixer = track.mixer_device
        for key, old in before.items():
            if key == "sends":
                if not isinstance(old, dict) or set(old) != set(sends):
                    raise ValueError("Supply a prior level for every changed send")
                for index, value in old.items():
                    self._guard_control(mixer.sends[int(index)], value, "Mixer")
            elif key in ("volume", "panning"):
                self._guard_control(getattr(mixer, key), old, "Mixer")
            elif type(old) is not bool or old != bool(getattr(track, key)):
                raise CommandFailure("stale_target", "Mixer changed. Preview again.")

    def _cmd_set_track_mixer(self, params):
        allowed = {"track_index", "track_type", "target_id", "expected_track_name", "volume", "volume_db",
                   "panning", "sends", "mute", "solo", "arm", "exclusive_solo", "expected_mixer", "expected_return_ids"}
        if set(params) - allowed:
            raise ValueError("Unknown mixer fields")
        track, kind, index = self._resolve_track(params, True)
        self._check_sound_edit(track)
        mixer = track.mixer_device
        changes = []
        if "volume" in params and "volume_db" in params:
            raise ValueError("Specify volume or volume_db, not both")
        for field in ("volume", "panning"):
            if field in params:
                parameter = getattr(mixer, field)
                value = self._checked_parameter_value(parameter, params[field])
                changes.append((parameter, "value", value))
        if "volume_db" in params:
            value = self._value_for_db(mixer.volume, params["volume_db"])
            changes.append((mixer.volume, "value", self._checked_parameter_value(mixer.volume, value)))
        sends = params.get("sends", {})
        if not isinstance(sends, dict) or len(sends) > 64:
            raise ValueError("sends must be an object with at most 64 indices")
        for key, value in sends.items():
            if kind == "master":
                raise ValueError("Master track has no sends")
            if not isinstance(key, string_types) or not key.isdigit():
                raise ValueError("Send keys must be decimal indices")
            send = mixer.sends[strict_index(int(key), "send_index", len(mixer.sends))]
            changes.append((send, "value", self._checked_parameter_value(send, value)))
        for field in ("mute", "solo", "arm"):
            if field in params:
                if type(params[field]) is not bool:
                    raise ValueError(field + " must be boolean")
                if kind == "master" or field == "arm" and (kind != "track" or not track.can_be_armed):
                    raise ValueError(field + " is unsupported on this track")
                changes.append((track, field, params[field]))
        exclusive = params.get("exclusive_solo", False)
        if type(exclusive) is not bool:
            raise ValueError("exclusive_solo must be boolean")
        if exclusive and params.get("solo") is not True:
            raise ValueError("exclusive_solo requires solo=true")
        if exclusive:
            for other in list(self._song.tracks) + list(self._song.return_tracks):
                if not same_live_object(other, track) and other.solo:
                    changes.append((other, "solo", False))
        if not changes:
            raise ValueError("No mixer changes requested")
        self._guard_mixer(track, params, sends)
        return self._transaction(changes, lambda: self._mixer_record(track, kind, index))


    def _transaction(self, changes, report=None, restore_changes=None):
        """Verify async Live property writes after a tick; rollback is also verified later."""
        snapshots = preflight_changes(changes)
        if restore_changes is not None:
            preflight_changes(restore_changes)
        state = {"error": None, "phase": "verify", "attempted": [], "restoring": False}
        def restore():
            failures = []
            restore_entries = restore_changes if restore_changes is not None else [(o, a, old) for o, a, old, value in reversed(state["attempted"])]
            for owner, attr, old in restore_entries:
                try:
                    setattr(owner, attr, old)
                except Exception as error:
                    failures.append({"field": attr, "message": error_text(error)})
            return failures
        def cleanup(failed):
            if failed and not state["restoring"]:
                failures = restore()
                if failures:
                    raise CommandFailure("rollback_failed", "Restore failed", {"rollback_complete": False, "rollback_failures": failures})
        def step():
            if state["phase"] == "verify":
                try:
                    if state["error"]:
                        raise state["error"]
                    for owner, attr, old, value in snapshots:
                        observed = getattr(owner, attr)
                        if not values_equal(observed, value):
                            if attr == "current_song_time":
                                raise ValueError("Readback mismatch for current_song_time (requested %r, got %r)" %
                                                 (value, observed))
                            raise ValueError("Readback mismatch for " + attr)
                    return report() if report else {"changed_fields": len(snapshots), "verified": True}
                except Exception as error:
                    state["error"] = error
                    state["restoring"] = True
                    state["failures"] = restore()
                    state["phase"] = "rollback"
                    return _WAIT_FOR_TICK
            failures = state["failures"]
            verify_entries = restore_changes if restore_changes is not None else [(o, a, old) for o, a, old, value in state["attempted"]]
            for owner, attr, old in verify_entries:
                try:
                    if not values_equal(getattr(owner, attr), old):
                        raise ValueError("restore readback mismatch")
                except Exception as error:
                    failures.append({"field": attr, "message": error_text(error)})
            raise CommandFailure("mutation_failed", text_type(state["error"]), {
                "rollback_complete": not failures, "rollback_failures": failures,
                "attempted_fields": len(state["attempted"])})
        for entry in snapshots:
            owner, attr, old, value = entry
            state["attempted"].append(entry)
            try:
                setattr(owner, attr, value)
            except Exception as error:
                state["error"] = error
                break
        return DeferredOperation(step, cleanup, max_ticks=4)


    def _identity_for(self, obj):
        # Equality matters: Live may return distinct Python wrappers for one LOM object.
        if not hasattr(self, "_target_identities"):
            self._target_identities = []
        for token, known in self._target_identities:
            if same_live_object(known, obj):
                return token
        token = uuid.uuid4().hex
        self._target_identities.append((token, obj))
        if len(self._target_identities) > MAX_TARGET_IDENTITIES:
            self._target_identities.pop(0)
        return token

    def _check_identity(self, obj, token, required=False):
        if token is None and not required:
            return
        if not isinstance(token, string_types) or not token:
            raise CommandFailure("identity_required", "Read the target identity before this operation")
        known = next((known for key, known in getattr(self, "_target_identities", []) if key == token), None)
        if known is None or not same_live_object(known, obj):
            raise CommandFailure("stale_target", "Target identity changed; read the target again")

    def _resolve_track(self, params, require_identity=False):
        kind = params.get("track_type", "track")
        if kind not in ("track", "return", "master"):
            raise ValueError("track_type must be track, return or master")
        tracks = ((self._song.master_track,) if kind == "master" else
                  self._song.return_tracks if kind == "return" else self._song.tracks)
        index = strict_index(params.get("track_index", 0), "track_index", len(tracks))
        track = tracks[index]
        expected = params.get("expected_track_name")
        if expected is not None and track.name != expected:
            raise CommandFailure("stale_target", "Track name changed")
        self._check_identity(track, params.get("target_id"), require_identity)
        return track, kind, index

    def _target_record(self, obj, **fields):
        fields.update({"target_id": self._identity_for(obj), "name": text_type(getattr(obj, "name", ""))})
        return fields

    def _get_target_identity(self, params):
        track, kind, index = self._resolve_track(params, "target_id" in params)
        record = self._target_record(track, track_type=kind, track_index=index)
        if params.get("with_clip_info"):
            record["is_midi_track"] = bool(getattr(track, "has_midi_input", False))
            record["is_frozen"] = bool(getattr(track, "is_frozen", False))
        if "clip_index" in params:
            slots = getattr(track, "clip_slots", ())
            clip_index = strict_index(params["clip_index"], "clip_index", len(slots))
            slot = slots[clip_index]
            self._check_identity(slot, params.get("slot_id"), "slot_id" in params)
            if "clip_id" in params:
                if not slot.has_clip:
                    raise CommandFailure("stale_target", "Session slot is now empty")
                self._check_identity(slot.clip, params["clip_id"], True)
            record["slot_id"] = self._identity_for(slot)
            record["clip"] = self._target_record(slot.clip, clip_index=clip_index) if slot.has_clip else None
            if record["clip"] and params.get("with_clip_info"):
                clip = slot.clip
                record["clip"].update(length=float(clip.length),
                                      is_recording=bool(getattr(clip, "is_recording", False)),
                                      is_midi_clip=bool(getattr(clip, "is_midi_clip", False)))
        return record

    def _guard_clip_content(self, clip, params):
        if "expected_beats" in params:
            beats = ([clip.loop_start, clip.loop_end] if getattr(clip, "looping", True)
                     else [clip.start_marker, clip.end_marker])
            if params["expected_beats"] != beats:
                raise CommandFailure("stale_target", "Clip markers changed. Preview again.")
        if "zero_start_length" in params:
            self._check_note_target(clip, params, True)
        if "revision" in params:
            if self._legacy_note_snapshot(clip)[1] != params["revision"]:
                raise CommandFailure("stale_target", "Clip notes changed. Preview again.")

    def _guard_direct_target(self, params, check_clip):
        """Validate every supplied guard independently, on the same tick as the edit."""
        if not any(k in params for k in ("target_id", "slot_id", "clip_id", "revision", "zero_start_length", "expected_beats")):
            return
        if params.get("track_type", "track") != "track":
            raise ValueError("Select a regular track")
        track = self._resolve_track(params, "target_id" in params)[0]
        if check_clip:
            slots = track.clip_slots
            slot = slots[strict_index(params.get("clip_index", 0), "clip_index", len(slots))]
            self._check_identity(slot, params.get("slot_id"), "slot_id" in params)
            if not slot.has_clip:
                raise CommandFailure("stale_target", "Session slot is now empty")
            self._check_identity(slot.clip, params.get("clip_id"), "clip_id" in params)
            self._guard_clip_content(slot.clip, params)


    def _safe_arm(self, track):
        """Read track.arm, returning False for tracks that have no arm state.

        Live raises RuntimeError("Master and Return Tracks have no 'Arm'
        state!") for group tracks as well as return and main tracks. A
        `getattr(track, "arm", False)` does not guard this: the attribute
        exists, so getattr's default never applies -- reading it is what
        throws, and the error is a RuntimeError rather than an AttributeError.

        Check can_be_armed first so the common path does not rely on raising,
        and keep a narrow catch for Live versions that do not expose that
        property on every track type.
        """
        try:
            if not getattr(track, "can_be_armed", False):
                return False
            return bool(track.arm)
        except (AttributeError, RuntimeError):
            return False

    def _create_midi_track(self, index):
        """Create a new MIDI track at the specified index"""
        try:
            # Create the track
            self._song.create_midi_track(index)
            
            # Get the new track
            new_track_index = len(self._song.tracks) - 1 if index == -1 else index
            new_track = self._song.tracks[new_track_index]
            
            result = {
                "index": new_track_index,
                "name": new_track.name
            }
            return result
        except Exception as e:
            self.log_message("Error creating MIDI track: " + error_text(e))
            raise

    def _create_audio_track(self, index):
        """Create a new audio track at the specified index"""
        try:
            # Create the track
            self._song.create_audio_track(index)

            # Get the new track
            new_track_index = len(self._song.tracks) - 1 if index == -1 else index
            new_track = self._song.tracks[new_track_index]

            result = {
                "index": new_track_index,
                "name": new_track.name
            }
            return result
        except Exception as e:
            self.log_message("Error creating audio track: " + error_text(e))
            raise


    def _set_track_name(self, track_index, name):
        """Set the name of a track"""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            
            # Set the name
            track = self._song.tracks[track_index]
            track.name = name
            
            result = {
                "name": track.name
            }
            return result
        except Exception as e:
            self.log_message("Error setting track name: " + error_text(e))
            raise
    
    def _create_clip(self, track_index, clip_index, length, guards=None):
        """Create a new MIDI clip in the specified track and clip slot"""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            
            track = self._song.tracks[track_index]
            
            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")
            
            clip_slot = track.clip_slots[clip_index]
            
            if guards:
                self._check_identity(track, guards.get("target_id"), "target_id" in guards)
                self._check_identity(clip_slot, guards.get("slot_id"), "slot_id" in guards)
                self._check_sound_edit(track)
            # Check if the clip slot already has a clip
            if clip_slot.has_clip:
                raise Exception("Clip slot already has a clip")
            
            if not getattr(track, "has_midi_input", True):
                raise ValueError("Select a MIDI track for a MIDI clip")
            clip_slot.create_clip(finite_number(length, "length", 0.001, 65536))

            clip = clip_slot.clip
            record = self._target_record(clip, length=clip.length)
            if guards and guards.get("read_revision"):
                rows, revision = self._legacy_note_snapshot(clip)
                record.update(count=len(rows), revision=revision)
            return record
        except Exception as e:
            self.log_message("Error creating clip: " + error_text(e))
            raise

    def _create_audio_clip(self, track_index, clip_index, path):
        """Create an audio clip in the specified audio track clip slot by importing a file.

        Requires Ableton Live 12.0.5 or newer (the underlying
        ClipSlot.create_audio_clip Live API was introduced in 12.0.5 — it is
        not available in earlier 12.0.x releases).
        """
        try:
            if not path:
                raise ValueError("Audio file path is required")

            if not os.path.isabs(path):
                raise ValueError("Audio file path must be absolute (got: %s)" % path)

            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")

            track = self._song.tracks[track_index]

            if getattr(track, "has_midi_input", False) or not getattr(track, "has_audio_input", True):
                raise ValueError("Track %d is not an audio track" % track_index)

            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")

            clip_slot = track.clip_slots[clip_index]

            if clip_slot.has_clip:
                raise Exception("Clip slot already has a clip")

            if not hasattr(clip_slot, "create_audio_clip"):
                raise Exception(
                    "ClipSlot.create_audio_clip is unavailable in this Ableton Live "
                    "version. Requires Live 12.0.5 or newer."
                )

            clip_slot.create_audio_clip(path)

            result = {
                "name": clip_slot.clip.name,
                "length": clip_slot.clip.length,
                "is_audio_clip": clip_slot.clip.is_audio_clip
            }
            return result
        except Exception as e:
            self.log_message("Error creating audio clip: " + error_text(e))
            raise

    def _add_notes_to_clip(self, track_index, clip_index, notes, guards=None):
        """Add MIDI notes to a clip"""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            
            track = self._song.tracks[track_index]
            
            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")
            
            clip_slot = track.clip_slots[clip_index]
            
            if not clip_slot.has_clip:
                raise Exception("No clip in slot")
            
            clip = clip_slot.clip

            if not getattr(clip, "is_midi_clip", False):
                raise Exception("Clip is not a MIDI clip")

            # Refuse before touching the clip: notes written into a Step
            # Sequencer clip are accepted and read back but never shown/played.
            midi_clip_type = self._checked_midi_clip_type_for_write(clip)
            self._check_note_target(clip, guards or {}, True)
            before = None
            if guards:
                self._check_identity(track, guards.get("target_id"), "target_id" in guards)
                self._check_identity(clip_slot, guards.get("slot_id"), "slot_id" in guards)
                self._check_identity(clip, guards.get("clip_id"), "clip_id" in guards)
                self._check_sound_edit(track, clip)
                if "revision" in guards:
                    before, revision = self._legacy_note_snapshot(clip)
                    if guards["revision"] != revision:
                        raise CommandFailure("stale_target", "Notes changed. Read get_notes and preview again.")
                    if not before and "zero_start_length" in guards:
                        # Composition promises an empty clip, including outside
                        # its loop. Only touch selection at commit, never preview.
                        try:
                            clip.select_all_notes()
                            if clip.get_selected_notes():
                                raise ValueError("Hidden notes outside markers. Choose an empty clip.")
                        finally:
                            clip.deselect_all_notes()

            # Validate everything first so a bad note leaves the clip untouched.
            specs = normalize_note_specs(notes)

            try:
                import Live
                Spec = Live.Clip.MidiNoteSpecification
            except Exception:
                Spec = None

            ignored_fields = []
            if Spec is not None and callable(getattr(clip, "add_new_notes", None)):
                clip.add_new_notes(tuple(Spec(**s) for s in specs))
                api_used = "add_new_notes"
            else:
                # Pre-Live-11 fallback: the tuple format has no slot for the
                # extended fields, so report which ones were dropped.
                if not callable(getattr(clip, "set_notes", None)):
                    raise ValueError("This Live version cannot add notes to this clip")
                additions = tuple(_legacy_note_tuple(s) for s in specs)
                if before is None and (callable(getattr(clip, "get_notes", None))
                                       or (guards and guards.get("verify"))):
                    before = self._legacy_note_snapshot(clip)[0]
                if before is not None:
                    if len(before) + len(additions) > 10000:
                        raise ValueError("Appending would exceed the 10000-note verification limit")
                    start, length = _note_window(clip)
                    if any(not start <= note[1] < start + length for note in additions):
                        raise ValueError("Place note starts inside the readable clip range")
                clip.set_notes(additions)
                api_used = "set_notes"
                ignored_fields = extended_fields_in(notes)

            result = {
                "note_count": len(specs),
                "api_used": api_used,
                "midi_clip_type": midi_clip_type,
            }
            if ignored_fields:
                result["ignored_fields"] = ignored_fields
            if api_used == "set_notes" and before is not None:
                # Compare all five fields and preserve multiplicity. A partial
                # append must never cause an automatic replay or global Undo.
                try:
                    actual, revision = self._legacy_note_snapshot(clip)
                    expected = sorted(before + additions)
                    if (len(actual) != len(expected) or any(
                            a[0] != b[0] or a[3:] != b[3:] or
                            abs(a[1] - b[1]) > 0.000035 or abs(a[2] - b[2]) > 0.000035
                            for a, b in zip(sorted(actual), expected))):
                        raise ValueError("Note readback mismatch")
                except Exception as error:
                    raise CommandFailure("append_unverified", error_text(error) +
                                         ". Check the notes before retrying. The edit may be partial.")
                result.update(verified=True, revision=revision)
            return result
        except Exception as e:
            self.log_message("Error adding notes to clip: " + error_text(e))
            raise

    
    def _set_clip_name(self, track_index, clip_index, name):
        """Set the name of a clip"""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            
            track = self._song.tracks[track_index]
            
            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")
            
            clip_slot = track.clip_slots[clip_index]
            
            if not clip_slot.has_clip:
                raise Exception("No clip in slot")
            
            clip = clip_slot.clip
            clip.name = name
            
            result = {
                "name": clip.name
            }
            return result
        except Exception as e:
            self.log_message("Error setting clip name: " + error_text(e))
            raise

    def _set_arrangement_clip_name(self, track_index, clip_index, name):
        """Set the name of a clip placed in the Arrangement timeline.

        clip_index indexes into track.arrangement_clips, in the same order
        as returned by _get_arrangement_clips (i.e. ordered by start_time).
        """
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")

            track = self._song.tracks[track_index]
            if not hasattr(track, "arrangement_clips"):
                raise ValueError("This Live version supports renaming Session clips only")
            arrangement_clips = list(track.arrangement_clips)

            if clip_index < 0 or clip_index >= len(arrangement_clips):
                raise IndexError("Clip index out of range")

            clip = arrangement_clips[clip_index]
            clip.name = name

            result = {
                "name": clip.name
            }
            return result
        except Exception as e:
            self.log_message("Error setting arrangement clip name: " + error_text(e))
            raise

    
    def _fire_clip(self, track_index, clip_index):
        """Fire a clip"""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            
            track = self._song.tracks[track_index]
            
            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")
            
            clip_slot = track.clip_slots[clip_index]
            
            if not clip_slot.has_clip:
                raise Exception("No clip in slot")
            
            self._check_launch()
            if getattr(clip_slot.clip, "is_recording", False):
                raise ValueError("Stop recording before launching this clip.")
            clip_slot.fire()
            
            result = {
                "fired": True
            }
            return result
        except Exception as e:
            self.log_message("Error firing clip: " + error_text(e))
            raise
    
    def _stop_clip(self, track_index, clip_index):
        """Stop a clip"""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            
            track = self._song.tracks[track_index]
            
            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")
            
            clip_slot = track.clip_slots[clip_index]
            
            clip_slot.stop()
            
            result = {
                "stopped": True
            }
            return result
        except Exception as e:
            self.log_message("Error stopping clip: " + error_text(e))
            raise

    def _delete_clip(self, track_index, clip_index):
        """Delete the clip in the given clip slot, freeing the slot for reuse."""
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")

            track = self._song.tracks[track_index]

            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")

            clip_slot = track.clip_slots[clip_index]

            if not clip_slot.has_clip:
                return {"deleted": False, "reason": "Clip slot was already empty"}

            clip_slot.delete_clip()

            return {"deleted": True}
        except Exception as e:
            self.log_message("Error deleting clip: " + error_text(e))
            raise


    
    
    # ── Arrangement view implementations ──────────────────────────────────────

    def _switch_to_arrangement_view(self):
        """Switch Ableton's main window to the Arrangement view"""
        try:
            self.application().view.show_view("Arranger")
            return {"view": "Arranger"}
        except Exception as e:
            self.log_message("Error switching to arrangement view: " + error_text(e))
            raise


    def _get_arrangement_clips(self, track_index):
        """Return all clips placed in the Arrangement timeline for a track.

        Each clip dict contains:
          name, start_time, end_time, length, color,
          is_midi_clip, is_audio_clip, is_playing
        """
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")

            track = self._song.tracks[track_index]
            clips = []

            if not hasattr(track, "arrangement_clips"):
                raise ValueError("Arrangement clips are unavailable on this host. Read Session clips instead.")
            for clip in track.arrangement_clips:
                clips.append({
                    "name": clip.name,
                    "start_time": clip.start_time,
                    "end_time": clip.end_time,
                    "length": clip.length,
                    "color": clip.color,
                    "is_midi_clip": clip.is_midi_clip,
                    "is_audio_clip": clip.is_audio_clip,
                    "is_playing": clip.is_playing
                })

            return {
                "track_index": track_index,
                "track_name": track.name,
                "clip_count": len(clips),
                "clips": clips
            }
        except Exception as e:
            self.log_message("Error getting arrangement clips: " + error_text(e))
            raise

    def _clear_notes_from_clip(self, track_index, clip_index):
        """Remove all MIDI notes from a Session clip.

        Pairs with _add_notes_to_clip to make a real replace (clear, then add),
        which the write-only API otherwise can't do. Counts notes first so the
        result can report how many were removed.
        """
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")

            track = self._song.tracks[track_index]

            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")

            clip_slot = track.clip_slots[clip_index]

            if not clip_slot.has_clip:
                raise Exception("No clip in slot")

            clip = clip_slot.clip

            if not clip.is_midi_clip:
                raise Exception("Clip is not a MIDI clip; no notes to clear")

            self._checked_midi_clip_type_for_write(clip)

            start, span = _note_window(clip)
            # A failed read is not an empty clip. Count before deleting.
            getter = getattr(clip, "get_notes_extended", None)
            remover = getattr(clip, "remove_notes_extended", None)
            if callable(getter) and callable(remover):
                cleared = len(getter(0, 128, start, span))
                remover(0, 128, start, span)
            elif callable(getattr(clip, "get_notes", None)) and callable(getattr(clip, "remove_notes", None)):
                cleared = len(clip.get_notes(start, 0, span, 128))
                clip.remove_notes(start, 0, span, 128)
            else:
                raise ValueError("This Live version cannot read and clear the clip's MIDI notes")

            return {
                "track_index": track_index,
                "clip_index": clip_index,
                "clip_name": clip.name,
                "cleared_count": cleared,
            }
        except Exception as e:
            self.log_message("Error clearing notes from clip: " + error_text(e))
            raise


    def _duplicate_session_clip_to_arrangement(self, track_index, clip_index, destination_time, guards=None):
        """Copy a Session-view clip into the Arrangement timeline.

        Uses the real Live API:
          track.duplicate_clip_to_arrangement(clip, destination_time)

        Also available in Live 9.7.7. destination_time is in beats from the
        start of the arrangement.
        """
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")

            track = self._song.tracks[track_index]

            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip slot index out of range")

            clip_slot = track.clip_slots[clip_index]

            if not clip_slot.has_clip:
                raise Exception(
                    "No clip in slot " + text_type(clip_index) +
                    " on track " + text_type(track_index)
                )

            clip = clip_slot.clip

            if not callable(getattr(track, "duplicate_clip_to_arrangement", None)):
                raise ValueError("This Live version cannot copy to Arrangement. Drag the Session clip into Arrangement manually.")
            if guards:
                self._check_identity(track, guards.get("target_id"), "target_id" in guards)
                self._check_identity(clip_slot, guards.get("slot_id"), "slot_id" in guards)
                self._check_identity(clip, guards.get("clip_id"), "clip_id" in guards)
                self._guard_clip_content(clip, guards)
            self._check_sound_edit(track, clip)
            destination_time = finite_number(destination_time, "destination_time", 0, 1e9)
            track.duplicate_clip_to_arrangement(clip, destination_time)

            return {
                "success": True,
                "track_index": track_index,
                "track_name": track.name,
                "clip_name": clip.name,
                "destination_time": destination_time
            }
        except Exception as e:
            self.log_message("Error duplicating clip to arrangement: " + error_text(e))
            raise

    def _create_locator(self, name, time_val):
        """Move, toggle and discover on separate ticks; never toggle an existing cue."""
        target = finite_number(time_val, "time", 0, 1e9)
        if not isinstance(name, string_types) or len(name) > 256:
            raise ValueError("Locator name must be a string of at most 256 characters")
        song = self._song
        if song.is_playing:
            raise ValueError("Stop playback before creating a locator")
        original = float(song.current_song_time)
        existing = [cue for cue in song.cue_points if abs(cue.time - target) < 1e-3]
        if len(existing) > 1:
            raise ValueError("Multiple locators at this time")
        def report(cue, created):
            result = {"time": cue.time, "created": created, "success": True}
            if name and cue.name != name:
                # Live 9 exposes CuePoint.name for reading only. Keep the
                # verified cue and report its actual label instead of toggling
                # it off again or claiming a rename that did not happen.
                try:
                    cue.name = name
                except (AttributeError, RuntimeError) as error:
                    if not isinstance(error, AttributeError) and "can't set attribute" not in error_text(error):
                        raise
                if cue.name != name:
                    result["warning"] = "Locator name is read-only here. Rename it in Arrangement."
            result["name"] = cue.name
            return result
        if existing:
            return report(existing[0], False)
        if not callable(getattr(song, "set_or_delete_cue", None)):
            raise ValueError("Locator creation is unavailable. Use Set in Arrangement while stopped.")
        state = {"phase": "position", "cue": None, "toggled": False}
        before = list(song.cue_points)
        def cleanup(failed):
            # A cue toggle has no object-specific delete API. Only undo our cue
            # while both its identity and the stopped playhead remain owned.
            try:
                if failed and state["toggled"]:
                    matches = [cue for cue in song.cue_points if abs(cue.time - target) < 1e-3]
                    owned = [cue for cue in matches if not any(same_live_object(cue, old) for old in before)]
                    if matches:
                        if (len(matches) != 1 or len(owned) != 1 or song.is_playing or
                                abs(song.current_song_time - target) >= 1e-3):
                            raise CommandFailure("rollback_incomplete", "Created locator could not be safely removed; inspect the set")
                        song.set_or_delete_cue()
            finally:
                if not song.is_playing and abs(song.current_song_time - target) < 1e-3:
                    song.current_song_time = original
        def step():
            if song.is_playing:
                raise CommandFailure("state_changed", "Playback started during locator creation")
            if state["phase"] == "position":
                if abs(song.current_song_time - target) >= 1e-3:
                    return _WAIT_FOR_TICK
                if any(abs(cue.time - target) < 1e-3 for cue in song.cue_points):
                    raise CommandFailure("state_changed", "A locator appeared before creation")
                state["toggled"] = True
                song.set_or_delete_cue()
                state["phase"] = "lookup"
                return _WAIT_FOR_TICK
            matches = [cue for cue in song.cue_points if abs(cue.time - target) < 1e-3 and
                       not any(same_live_object(cue, old) for old in before)]
            if not matches:
                return _WAIT_FOR_TICK
            if len(matches) != 1:
                raise CommandFailure("ambiguous_target", "Cannot identify created locator")
            return report(matches[0], True)
        try:
            song.current_song_time = target
        except Exception:
            cleanup(True)
            raise
        return DeferredOperation(step, cleanup, max_ticks=20)

    def _get_locators(self, params):
        return {"locators": [self._target_record(cue, cue_index=i, time=float(cue.time)) for i, cue in enumerate(self._song.cue_points[:1024])]}



    # ── Browser implementations ───────────────────────────────────────────────

    _BROWSER_CATEGORIES = ("instruments", "audio_effects", "midi_effects", "drums",
                           "sounds", "plugins", "max_for_live", "packs",
                           "user_library", "current_project", "clips", "samples",
                           "user_folders", "legacy_libraries")

    class _BrowserPlaces(object):
        # In Live 9 these two Places collections are lists, not BrowserItems.
        is_folder = True
        def __init__(self, name, children):
            self.name = name
            self.children = children

    @staticmethod
    def _browser_category(name):
        key = "_".join(name.strip().lower().split())
        return "plugins" if key in ("plug-ins", "plug_ins") else key

    def _cmd_get_browser_roots(self, params):
        roots, _ = self._browser_roots()
        return {"roots": [name for name, _ in roots]}

    def _browser_roots(self, category=None, browser=None):
        if browser is None:
            browser = getattr(self.application(), "browser", None)
        if browser is None:
            raise ValueError("Browser is not available in this Live version or is still loading")
        if category is not None:
            category = self._browser_category(category)
            if category not in self._BROWSER_CATEGORIES:
                raise ValueError("Unknown browser category. List the available browser roots")
        roots, unavailable = [], []
        for name in ((category,) if category else self._BROWSER_CATEGORIES):
            try:
                root = getattr(browser, name, None)
                if root is not None and name in ("user_folders", "legacy_libraries"):
                    root = self._BrowserPlaces(name, root)
            except (AttributeError, RuntimeError):
                root = None
            if root is None:
                unavailable.append(name)
            else:
                roots.append((name, root))
        return roots, unavailable

    @staticmethod
    def _browser_text(value):
        if isinstance(value, bytes):
            return value.decode("utf-8", "replace")
        return text_type(value)

    @staticmethod
    def _browser_children(item):
        # Live 9 exposes a lazy iterator. Avoid materializing whole sample
        # libraries just to show the first page or look up a native device.
        try:
            source = getattr(item, "iter_children", None)
            if source is not None:
                return iter(source() if callable(source) else source)
        except (AttributeError, RuntimeError, TypeError):
            pass
        return iter(getattr(item, "children", ()))

    def _browser_kind(self, item, path):
        # Live marks clips, Sets and raw samples loadable too. A device load
        # must not import media into the selected slot or replace a Live Set.
        uri = self._browser_text(getattr(item, "uri", None) or "").lower()
        name = self._browser_text(item.name).lower()
        root = self._browser_category(path.split("/", 1)[0])
        loadable = getattr(item, "is_loadable", False)
        if not loadable and getattr(item, "is_folder", False):
            return "folder"
        names = [name] + re.split("[?#&]", uri.replace("%2e", "."))
        if root == "samples" or uri.startswith("sample:") or any(
                n.endswith((".wav", ".wave", ".aif", ".aiff", ".aifc", ".mp3", ".flac",
                            ".ogg", ".m4a", ".mp4", ".aac", ".wma", ".caf", ".rex", ".rx2"))
                for n in names):
            return "sample"
        if root == "clips" or any(n.endswith((".alc", ".mid", ".midi")) for n in names):
            return "clip"
        if any(n.endswith((".als", ".alp", ".asdg")) for n in names):
            return "set"
        if not loadable:
            return "other"
        if getattr(item, "is_device", False) or uri.startswith(("device:", "vst:", "au:", "plugin#", "query:plugins#vst:")):
            return "device"
        if uri.startswith("preset:") or any(n.endswith((".adv", ".adg", ".amxd", ".fxp", ".fxb", ".aupreset")) for n in names):
            return "preset"
        # In mixed folders require positive evidence of a device or preset.
        if root in ("user_folders", "legacy_libraries", "user_library", "current_project", "packs", "drums") or uri.startswith("file:"):
            return "other"
        return "preset"

    def _browser_record(self, item, path, kind_filter=None):
        from collections import OrderedDict

        folder = getattr(item, "is_folder", None)
        if folder is None:
            folder = next(self._browser_children(item), None) is not None
        kind = self._browser_kind(item, path)
        if folder and not getattr(item, "is_loadable", False):
            kind = "folder"
        if kind_filter is not None and kind_filter != kind:
            return None
        uri = self._browser_text(getattr(item, "uri", None) or "")
        if uri:
            if not hasattr(self, "_uri_cache"):
                self._uri_cache = OrderedDict()
            cache = self._uri_cache
            cache.pop(uri, None)
            cache[uri] = (item, path)
            if len(cache) > 256:
                cache.popitem(last=False)
        return {"name": self._browser_text(item.name), "uri": uri or path,
                "is_folder": bool(folder), "is_device": bool(getattr(item, "is_device", False)),
                "kind": kind, "is_loadable": kind in ("device", "preset")}

    def _browser_path(self, path):
        if not isinstance(path, string_types) or not path or len(path) > 4096:
            raise ValueError("Supply a browser path such as instruments/Operator")
        parts = path.strip("/").split("/")
        if len(parts) > 13 or "" in parts:
            raise ValueError("Browser paths need a category and at most 12 nonempty subfolders")
        category = self._browser_category(parts[0])
        roots, _ = self._browser_roots(category)
        if not roots:
            raise ValueError("Browser category unavailable in this Live installation: " + category)
        current = roots[0][1]
        remaining = 1024
        for part in parts[1:]:
            for child in self._browser_children(current):
                remaining -= 1
                if remaining < 0:
                    raise ValueError("Browser path scan limit reached. Search and use the returned URI")
                if self._browser_text(child.name).lower() == part.lower():
                    current = child
                    break
            else:
                raise ValueError("Browser path part '{0}' not found. List the parent folder first".format(part))
        return current

    def _browser_origin(self, item, uri):
        cached = getattr(self, "_uri_cache", {}).get(uri)
        return cached[1] if cached and cached[0] is item else uri

    def _get_browser_item(self, uri, path):
        browser = getattr(self.application(), "browser", None)
        item = self._find_browser_item_by_uri(browser, uri) if uri else None
        if item is not None:
            path = self._browser_origin(item, uri)
        elif path:
            item = self._browser_path(path)
        result = {"uri": uri, "path": path, "found": item is not None}
        if item is not None:
            result["item"] = self._browser_record(item, path or uri)
        return result

    def _load_instrument_or_effect(self, track_index, uri):
        return self._load_browser_item(track_index, uri)

    def _cmd_preview_browser(self, params):
        browser = getattr(self.application(), "browser", None)
        action = params.get("action")
        if action not in ("preview", "stop"):
            raise ValueError("Use preview with a browser URI, or stop")
        stop = getattr(browser, "stop_preview", None)
        if not callable(stop):
            raise ValueError("Browser preview control is unavailable. Use Live's browser to audition")
        if action == "stop":
            stop()
            return {"preview": "stop_requested"}
        preview = getattr(browser, "preview_item", None)
        if not callable(preview):
            raise ValueError("Browser preview is unavailable. Audition in Live's browser")
        uri = params.get("uri")
        item = self._find_browser_item_by_uri(browser, uri)
        kind = self._browser_kind(item, self._browser_origin(item, uri)) if item is not None else None
        if kind != "sample" and not (kind == "preset" and getattr(item, "is_loadable", False)):
            raise ValueError("Choose an individual sample or preset from the browser")
        preview(item)
        return {"preview": "requested", "item": self._browser_text(item.name)}

    def _load_browser_item(self, track_index, item_uri, guards=None):
        strict_index(track_index, "track_index", len(self._song.tracks))
        track = self._song.tracks[track_index]
        guards = guards or {}
        self._check_identity(track, guards.get("target_id"), "target_id" in guards)
        self._check_sound_edit(track)
        browser = getattr(self.application(), "browser", None)
        if not callable(getattr(browser, "load_item", None)):
            raise ValueError("Browser loading is unavailable in this Live version or is still starting")
        if getattr(browser, "hotswap_target", None) is not None:
            raise ValueError("Exit Live's Hot-Swap mode before loading a device on a track")
        item = self._find_browser_item_by_uri(browser, item_uri)
        if item is None:
            raise ValueError("Browser item unavailable. Search or list the folder and use the returned URI")
        if "expected_uri" in guards and guards["expected_uri"] != self._browser_text(getattr(item, "uri", None) or item_uri):
            raise CommandFailure("stale_target", "Browser URI changed. Search again.")
        if not getattr(item, "is_loadable", False):
            raise ValueError("Browser item is not loadable. List its presets and choose a loadable item")
        origin = self._browser_origin(item, item_uri)
        kind = self._browser_kind(item, origin)
        if kind == "sample":
            raise ValueError("Raw sample import is unavailable here. Preview it, then drag it into Simpler or a Drum Rack pad in Live")
        if kind not in ("device", "preset"):
            raise ValueError("Choose an identified device or preset. Open clips, Sets or other files manually in Live")
        before = list(track.devices)
        if ("expected_device_count" in guards and
                strict_index(guards["expected_device_count"], "expected_device_count") != len(before)):
            raise CommandFailure("stale_target", "Device chain changed. Inspect the track again.")
        if "expected_device_ids" in guards:
            expected = guards["expected_device_ids"]
            if not isinstance(expected, list) or len(expected) != len(before):
                raise CommandFailure("stale_target", "Device chain changed. Inspect the track again.")
            for device, token in zip(before, expected):
                self._check_identity(device, token, True)
        if len(before) > 128:
            raise ValueError("Device chain exceeds completion-check bound")
        # A second instrument can replace the existing sound even when the
        # Browser's Hot-Swap mode is off. Keep effects usable on this track.
        root = self._browser_category(origin.split("/", 1)[0])
        if root in ("instruments", "drums", "sounds") and before and (
                (getattr(track, "has_midi_input", False) and getattr(track, "has_audio_output", False))
                or any(self._get_device_type(d) in ("instrument", "drum_machine") for d in before)):
            raise ValueError("Track already has an instrument. Load this sound onto a fresh MIDI track.")
        view = self._song.view
        selected = view.selected_track
        remaining = [50]
        def cleanup(failed):
            if same_live_object(view.selected_track, track):
                view.selected_track = selected
        def step():
            current_index = next((i for i, current in enumerate(self._song.tracks)
                                  if same_live_object(track, current)), None)
            if current_index is None:
                raise CommandFailure("stale_target", "Load target disappeared")
            after = list(track.devices)
            # A preset may move parameters in place, but so can automation.
            # Only a newly observed device identity verifies a load.
            new_indices = [i for i, d in enumerate(after)
                           if (i >= len(before) or not same_live_object(d, before[i]))
                           and not any(same_live_object(d, old) for old in before)]
            if not new_indices:
                remaining[0] -= 1
                if not remaining[0]:
                    raise CommandFailure("load_unverified", "No new device observed. A preset may have changed "
                                         "in place. Inspect the target track before retrying.")
                return _WAIT_FOR_TICK
            return {"loaded": True, "settled": True, "item_name": self._browser_text(item.name),
                    "track_name": self._browser_text(track.name), "track_index": current_index,
                    "uri": item_uri, "device_indices": new_indices,
                    "target_id": self._identity_for(track),
                    "device_ids": [self._identity_for(after[i]) for i in new_indices],
                    "new_devices": [self._browser_text(after[i].name) for i in new_indices]}
        try:
            view.selected_track = track
            if not same_live_object(view.selected_track, track):
                raise ValueError("Could not select target track for browser load")
            if getattr(browser, "hotswap_target", None) is not None:
                raise ValueError("Exit Live's Hot-Swap mode before loading a device on a track")
            browser.load_item(item)
        except Exception:
            cleanup(True)
            raise
        return DeferredOperation(step, cleanup, max_ticks=remaining[0])


    
    # Substring markers that point a URI at a likely root. Unmatched URIs fall
    # back to the default search order.
    _URI_ROOT_HINTS = (
        ('plugins',       ('vst:', 'vst3:', 'au:', 'query:plugins', 'plugin#')),
        ('max_for_live',  ('max for live', 'maxforlive', 'm4l', 'query:max')),
        ('user_library',  ('user library', 'userlibrary', 'query:user library', 'query:user-library')),
        ('packs',         ('query:packs', '/packs/')),
        ('samples',       ('query:samples', 'sample:', '/samples/')),
        ('drums',         ('query:drums', '/drums/')),
        ('instruments',   ('query:instruments', '/instruments/')),
        ('sounds',        ('query:sounds', '/sounds/')),
        ('audio_effects', ('query:audio effects', 'audioeffects', '/audio_effects/')),
        ('midi_effects',  ('query:midi effects', 'midieffects', '/midi_effects/')),
    )

    def _order_roots_by_uri(self, roots, uri):
        """Reorder ``roots`` so the URI's likely root is walked first."""
        if not isinstance(uri, string_types) or not uri:
            return roots
        lowered = uri.lower()
        for attr, markers in self._URI_ROOT_HINTS:
            if any(m in lowered for m in markers):
                head = [(a, r) for (a, r) in roots if a == attr]
                tail = [(a, r) for (a, r) in roots if a != attr]
                return head + tail
        return roots

    def _find_browser_item_by_uri(self, browser, uri):
        if not isinstance(uri, string_types) or not uri.strip() or len(uri) > 4096:
            raise ValueError("Specify a browser URI or path such as instruments/Operator")
        if self._browser_category(uri.split("/", 1)[0]) in self._BROWSER_CATEGORIES:
            return self._browser_path(uri)

        # Search and paginated listings cache what they actually returned.
        # Validate the native handle again after a browser refresh.
        cached = getattr(self, "_uri_cache", {}).get(uri)
        if cached is not None:
            try:
                if self._browser_text(cached[0].uri) == uri:
                    return cached[0]
            except (AttributeError, RuntimeError):
                pass
        # Direct native URIs still work without a prior query. Never recurse
        # through a user's entire library in a single display callback.
        roots, _ = self._browser_roots(browser=browser)
        remaining = 256
        for category, root in self._order_roots_by_uri(roots, uri):
            try:
                for item in self._browser_children(root):
                    if self._browser_text(getattr(item, "uri", "") or "") == uri:
                        self._browser_record(item, category + "/" + self._browser_text(item.name))
                        return item
                    remaining -= 1
                    if not remaining:
                        return None
            except (AttributeError, RuntimeError):
                continue
        return None

    # Helper methods

    def _find_blend_parameter(self, device):
        """Find Dry/Wet, Mix, or Amount on a device for Magnitude mapping."""
        preferred = ("Dry/Wet", "Dry Wet", "Mix", "Amount")
        by_name = {}
        for param in device.parameters:
            try:
                by_name[param.name] = param
            except Exception:
                continue
        for name in preferred:
            if name in by_name:
                return by_name[name], name
        # Case-insensitive fallback
        lowered = dict((k.lower(), (v, k)) for k, v in by_name.items())
        for name in preferred:
            hit = lowered.get(name.lower())
            if hit:
                return hit[0], hit[1]
        return None, None

    def _inspect_rack(self, track_index, device_index=0):
        """Inspect a rack's nested devices and blend parameters."""
        if track_index < 0 or track_index >= len(self._song.tracks):
            raise IndexError("Track index out of range")
        track = self._song.tracks[track_index]
        if device_index < 0 or device_index >= len(track.devices):
            raise IndexError("Device index out of range")
        rack = track.devices[device_index]
        if not getattr(rack, "can_have_chains", False):
            raise ValueError("Device '{0}' is not a rack".format(rack.name))

        devices_info = []
        for chain_index, chain in enumerate(rack.chains):
            for nested in chain.devices:
                blend, blend_name = self._find_blend_parameter(nested)
                param_names = []
                try:
                    param_names = [p.name for p in nested.parameters]
                except Exception:
                    pass
                devices_info.append({
                    "chain_index": chain_index,
                    "name": nested.name,
                    "class_name": nested.class_name,
                    "blend_param": blend_name,
                    "parameters": param_names,
                })

        return {
            "track_index": track_index,
            "device_index": device_index,
            "rack_name": rack.name,
            "has_macro_map": hasattr(rack, "macro_map"),
            "has_rename_macro": hasattr(rack, "rename_macro"),
            "macros_mapped": list(getattr(rack, "macros_mapped", [])),
            "devices": devices_info,
        }

    def _map_rack_magnitude(self, track_index, device_index=0, macro_name="Magnitude"):
        """Rename Macro 1 and map nested Dry/Wet (or Mix/Amount) params to it."""
        if track_index < 0 or track_index >= len(self._song.tracks):
            raise IndexError("Track index out of range")
        track = self._song.tracks[track_index]
        if device_index < 0 or device_index >= len(track.devices):
            raise IndexError("Device index out of range")
        rack = track.devices[device_index]
        if not getattr(rack, "can_have_chains", False):
            raise ValueError("Device '{0}' is not a rack".format(rack.name))
        if not hasattr(rack, "macro_map"):
            raise RuntimeError(
                "RackDevice.macro_map is unavailable in this Live version")

        # Ensure at least one macro is visible
        try:
            visible = int(getattr(rack, "visible_macro_count", 1) or 1)
            while visible < 1 and hasattr(rack, "add_macro"):
                rack.add_macro()
                visible = int(rack.visible_macro_count)
        except Exception as e:
            self.log_message("Could not adjust visible macros: {0}".format(e))

        if hasattr(rack, "rename_macro"):
            rack.rename_macro(0, macro_name)
        else:
            # Fallback: Macro 1 is usually parameters[1] (0 = Device On)
            try:
                if len(rack.parameters) > 1:
                    rack.parameters[1].name = macro_name
            except Exception:
                pass

        mapped = []
        skipped = []
        for chain_index, chain in enumerate(rack.chains):
            for nested in chain.devices:
                blend, blend_name = self._find_blend_parameter(nested)
                if not blend:
                    skipped.append({
                        "device": nested.name,
                        "reason": "no Dry/Wet, Mix, or Amount parameter",
                    })
                    continue
                try:
                    rack.macro_map(0, blend)
                    mapped.append({
                        "device": nested.name,
                        "parameter": blend_name,
                        "chain_index": chain_index,
                    })
                except Exception as e:
                    skipped.append({
                        "device": nested.name,
                        "parameter": blend_name,
                        "reason": error_text(e),
                    })

        return {
            "rack_name": rack.name,
            "macro_name": macro_name,
            "macro_index": 0,
            "mapped": mapped,
            "skipped": skipped,
            "macros_mapped": list(getattr(rack, "macros_mapped", [])),
        }
    
    def _get_device_type(self, device):
        """Get the type of a device"""
        try:
            if getattr(device, "can_have_drum_pads", False):
                return "drum_machine"
            if getattr(device, "can_have_chains", False):
                return "rack"
            if hasattr(device, "type"):
                import Live
                for kind in ("instrument", "audio_effect", "midi_effect"):
                    if device.type == getattr(Live.Device.DeviceType, kind, None):
                        return kind
            if "instrument" in getattr(device, "class_display_name", "").lower():
                return "instrument"
            elif "audio_effect" in device.class_name.lower():
                return "audio_effect"
            elif "midi_effect" in device.class_name.lower():
                return "midi_effect"
            else:
                return "unknown"
        except:
            return "unknown"

    # ── Passive human-UI listeners ──────────────────────────────────────────────

    def _enqueue_passive(self, event_type, detail=None, track_index=None, clip_index=None):
        """Append a coarse human-UI event (capped FIFO)."""
        evt = {
            "type": event_type,
            "ts": time.time(),
            "track_index": track_index,
            "clip_index": clip_index,
            "detail": detail if detail is not None else {},
        }
        with self._passive_lock:
            self._passive_events.append(evt)
            if len(self._passive_events) > self._passive_max:
                self._passive_events = self._passive_events[-self._passive_max:]

    def _drain_passive_events(self):
        """Return and clear the passive event queue (called by MCP poller)."""
        with self._passive_lock:
            events = list(self._passive_events)
            self._passive_events = []
        return {"events": events, "count": len(events)}

    def _safe_add_listener(self, obj, add_name, callback):
        try:
            if obj is not None and hasattr(obj, add_name):
                getattr(obj, add_name)(callback)
                return True
        except Exception as e:
            self.log_message("add listener %s failed: %s" % (add_name, error_text(e)))
        return False

    def _safe_remove_listener(self, obj, remove_name, callback):
        try:
            if obj is not None and hasattr(obj, remove_name):
                getattr(obj, remove_name)(callback)
        except Exception:
            pass

    def _setup_passive_listeners(self):
        """Register high-signal LOM listeners for Mode C / assisted human edits."""
        song = self._song

        def on_tempo():
            try:
                self._enqueue_passive("tempo_changed", {"tempo": float(song.tempo)})
            except Exception:
                self._enqueue_passive("tempo_changed")

        def on_sig_num():
            try:
                self._enqueue_passive(
                    "time_signature_changed",
                    {
                        "signature_numerator": int(song.signature_numerator),
                        "signature_denominator": int(song.signature_denominator),
                    },
                )
            except Exception:
                self._enqueue_passive("time_signature_changed")

        def on_sig_den():
            on_sig_num()

        def on_is_playing():
            try:
                self._enqueue_passive(
                    "playback_changed",
                    {"is_playing": bool(song.is_playing)},
                )
            except Exception:
                self._enqueue_passive("playback_changed")

        def on_tracks():
            count = len(song.tracks)
            previous = getattr(self, "_passive_track_count", None)
            self._passive_track_count = count
            detail = {"track_count": count}
            if previous is not None:
                detail["previous_count"] = previous
                detail["removed"] = count < previous
                detail["added"] = count > previous
            self._enqueue_passive("tracks_changed", detail)
            try:
                self._rebind_track_listeners()
            except Exception as e:
                self.log_message("rebind track listeners failed: " + error_text(e))

        self._safe_add_listener(song, "add_tempo_listener", on_tempo)
        self._safe_add_listener(song, "add_signature_numerator_listener", on_sig_num)
        self._safe_add_listener(song, "add_signature_denominator_listener", on_sig_den)
        self._safe_add_listener(song, "add_is_playing_listener", on_is_playing)
        self._safe_add_listener(song, "add_tracks_listener", on_tracks)

        self._song_passive_callbacks = [
            ("tempo_listener", on_tempo),
            ("signature_numerator_listener", on_sig_num),
            ("signature_denominator_listener", on_sig_den),
            ("is_playing_listener", on_is_playing),
            ("tracks_listener", on_tracks),
        ]

        self._rebind_track_listeners()
        self.log_message("Passive LOM listeners registered")

    def _teardown_passive_listeners(self):
        song = getattr(self, "_song", None)
        for suffix, cb in getattr(self, "_song_passive_callbacks", []):
            self._safe_remove_listener(song, "remove_" + suffix, cb)
        self._clear_track_listeners()

    def _clear_track_listeners(self):
        for track, bindings in getattr(self, "_passive_track_bindings", []):
            for add_name, callback in bindings:
                remove_name = "remove_" + add_name[len("add_"):]
                target = getattr(callback, "_passive_target", None)
                if target is not None:
                    self._safe_remove_listener(target, remove_name, callback)
                else:
                    self._safe_remove_listener(track, remove_name, callback)
        self._passive_track_bindings = []

    def _rebind_track_listeners(self):
        self._clear_track_listeners()
        song = self._song
        for track_index, track in enumerate(song.tracks):
            bindings = []

            def make_track_cb(kind, t_index):
                def _cb():
                    detail = {}
                    try:
                        t = song.tracks[t_index]
                        if kind == "name_changed":
                            detail["name"] = t.name
                        elif kind == "mute_changed":
                            detail["mute"] = bool(t.mute)
                        elif kind == "solo_changed":
                            detail["solo"] = bool(t.solo)
                        elif kind == "arm_changed":
                            detail["arm"] = self._safe_arm(t)
                        elif kind == "devices_changed":
                            detail["device_count"] = len(t.devices)
                        elif kind == "volume_changed":
                            detail["volume"] = float(t.mixer_device.volume.value)
                        elif kind == "panning_changed":
                            detail["panning"] = float(t.mixer_device.panning.value)
                    except Exception:
                        pass
                    self._enqueue_passive(kind, detail, track_index=t_index)
                return _cb

            pairs = [
                ("add_name_listener", "name_changed"),
                ("add_mute_listener", "mute_changed"),
                ("add_solo_listener", "solo_changed"),
                ("add_arm_listener", "arm_changed"),
                ("add_devices_listener", "devices_changed"),
            ]
            for add_name, kind in pairs:
                cb = make_track_cb(kind, track_index)
                if self._safe_add_listener(track, add_name, cb):
                    bindings.append((add_name, cb))

            try:
                mixer = track.mixer_device
                vol_cb = make_track_cb("volume_changed", track_index)
                vol_cb._passive_target = mixer.volume
                if self._safe_add_listener(mixer.volume, "add_value_listener", vol_cb):
                    bindings.append(("add_value_listener", vol_cb))
                pan_cb = make_track_cb("panning_changed", track_index)
                pan_cb._passive_target = mixer.panning
                if self._safe_add_listener(mixer.panning, "add_value_listener", pan_cb):
                    bindings.append(("add_value_listener", pan_cb))
            except Exception as e:
                self.log_message("mixer listeners failed on track %d: %s" % (track_index, error_text(e)))

            try:
                for clip_index, slot in enumerate(track.clip_slots):
                    def make_slot_cb(t_index, c_index):
                        def _cb():
                            has = False
                            try:
                                has = bool(song.tracks[t_index].clip_slots[c_index].has_clip)
                            except Exception:
                                pass
                            self._enqueue_passive(
                                "clip_slot_changed",
                                {"has_clip": has},
                                track_index=t_index,
                                clip_index=c_index,
                            )
                            try:
                                self._bind_clip_listeners(t_index, c_index)
                            except Exception:
                                pass
                        return _cb

                    slot_cb = make_slot_cb(track_index, clip_index)
                    slot_cb._passive_target = slot
                    if self._safe_add_listener(slot, "add_has_clip_listener", slot_cb):
                        bindings.append(("add_has_clip_listener", slot_cb))
                    if slot.has_clip:
                        self._bind_clip_listeners(track_index, clip_index, bindings)
            except Exception as e:
                self.log_message("clip slot listeners failed on track %d: %s" % (track_index, error_text(e)))

            self._passive_track_bindings.append((track, bindings))

    def _bind_clip_listeners(self, track_index, clip_index, bindings=None):
        try:
            track = self._song.tracks[track_index]
            slot = track.clip_slots[clip_index]
            if not slot.has_clip:
                return
            clip = slot.clip

            def on_name():
                name = ""
                try:
                    name = clip.name
                except Exception:
                    pass
                self._enqueue_passive(
                    "clip_name_changed",
                    {"name": name},
                    track_index=track_index,
                    clip_index=clip_index,
                )

            def on_notes():
                self._enqueue_passive(
                    "clip_notes_changed",
                    {},
                    track_index=track_index,
                    clip_index=clip_index,
                )

            def on_playing():
                playing = False
                try:
                    playing = bool(clip.is_playing)
                except Exception:
                    pass
                self._enqueue_passive(
                    "clip_playing_changed",
                    {"is_playing": playing},
                    track_index=track_index,
                    clip_index=clip_index,
                )

            for add_name, cb in [
                ("add_name_listener", on_name),
                ("add_notes_listener", on_notes),
                ("add_playing_status_listener", on_playing),
            ]:
                cb._passive_target = clip
                if self._safe_add_listener(clip, add_name, cb):
                    if bindings is not None:
                        bindings.append((add_name, cb))
        except Exception as e:
            self.log_message(
                "bind clip listeners %d/%d failed: %s"
                % (track_index, clip_index, error_text(e))
            )

    # ── Dataset / state snapshot helpers ──────────────────────────────────────

    def _safe_attr(self, obj, attr, cast=None, default=None):
        try:
            val = getattr(obj, attr)
            if callable(val):
                return default
            if cast is not None:
                return cast(val)
            return val
        except Exception:
            return default

    def _midi_clip_type(self, clip):
        """Live 13's Clip.midi_clip_type (0 = piano roll, 1 = Step Sequencer).

        None only when the clip is not a MIDI clip or the property does not
        exist (AttributeError: Live <= 12), so older Live behaves as before.

        Fails closed otherwise: if the property exists but cannot be read, or
        holds something that is not an integer, this raises rather than
        returning None. None means "normal MIDI clip" to the write guard, and
        Live silently accepts invisible notes in Step Sequencer clips, so an
        unreadable type must never be mistaken for a safe one.
        """
        if not getattr(clip, "is_midi_clip", False):
            return None
        try:
            value = clip.midi_clip_type
        except AttributeError:
            return None
        except Exception as e:
            raise Exception("Could not read midi_clip_type: %s" % e)
        if isinstance(value, bool):
            raise Exception("Unexpected midi_clip_type value: %s" % _short_repr(value))
        try:
            as_int = int(value)
        except Exception:
            raise Exception("Unexpected midi_clip_type value: %s" % _short_repr(value))
        # Only a float can be non-integral; an int-like enum (as Boost.Python
        # exposes Live enums) must pass even if it does not compare equal.
        if isinstance(value, float) and as_int != value:
            raise Exception("Unexpected midi_clip_type value: %s" % _short_repr(value))
        return as_int

    def _checked_midi_clip_type_for_write(self, clip):
        """Return the clip type, refusing anything but a plain MIDI clip."""
        try:
            midi_clip_type = self._midi_clip_type(clip)
        except Exception as e:
            raise Exception(
                "Refusing to modify notes: cannot determine whether this is a "
                "Step Sequencer clip (%s). Notes written to a Step Sequencer "
                "clip are stored invisibly." % e)
        if midi_clip_type:
            raise Exception(step_sequencer_error(midi_clip_type))
        return midi_clip_type

    def _is_non_standard_midi_clip(self, clip):
        """True for any MIDI clip that is not a plain piano-roll clip.

        Checked as != 0 rather than == 1: other values may exist and none of
        them is known to show API-written notes. Raises when the type cannot
        be determined (see _midi_clip_type).
        """
        return bool(self._midi_clip_type(clip))

    def _clip_type_info(self, clip):
        """Fields that tell a reader whether the returned notes are trustworthy.

        Readers must not fail a whole track or snapshot over one clip, so an
        unreadable type is reported instead of raised, and it counts as
        "may not match the UI".
        """
        try:
            midi_clip_type = self._midi_clip_type(clip)
        except Exception as e:
            return {
                "midi_clip_type": None,
                "midi_clip_type_error": error_text(e),
                "notes_may_not_match_ui": True,
            }
        return {
            "midi_clip_type": midi_clip_type,
            "notes_may_not_match_ui": bool(midi_clip_type),
        }


    def _notes_from_clip(self, clip, strict=False):
        """Extract MIDI notes from a clip (incl. MPE/expression when available)."""
        notes = []
        if not clip or not getattr(clip, "is_midi_clip", False):
            return notes

        if callable(getattr(clip, "get_notes_extended", None)):
            try:
                start, span = _note_window(clip)
                raw = clip.get_notes_extended(0, 128, start, span)
                for n in raw:
                    entry = {
                        "pitch": int(getattr(n, "pitch", 0)),
                        "start_time": float(getattr(n, "start_time", 0.0)),
                        "duration": float(getattr(n, "duration", 0.0)),
                        "velocity": float(getattr(n, "velocity", 0)),
                        "mute": bool(getattr(n, "mute", False)),
                    }
                    for opt, caster in [
                        ("probability", float),
                        ("velocity_deviation", float),
                        ("release_velocity", float),
                        ("note_id", int),
                    ]:
                        if hasattr(n, opt):
                            try:
                                entry[opt] = caster(getattr(n, opt))
                            except Exception:
                                pass
                    for opt in ("pitch_bend_range", "pressure", "timbre", "slide"):
                        if hasattr(n, opt):
                            try:
                                entry[opt] = float(getattr(n, opt))
                            except Exception:
                                pass
                    notes.append(entry)
                return notes
            except Exception as e:
                if strict and not callable(getattr(clip, "get_notes", None)):
                    raise
                notes = []
                self.log_message("get_notes_extended failed, falling back: " + error_text(e))

        if callable(getattr(clip, "get_notes", None)):
            try:
                start, span = _note_window(clip)
                raw = clip.get_notes(start, 0, span, 128)
                for n in raw:
                    notes.append({
                        "pitch": int(n[0]),
                        "start_time": float(n[1]),
                        "duration": float(n[2]),
                        "velocity": float(n[3]),
                        "mute": bool(n[4]) if len(n) > 4 else False,
                    })
            except Exception as e:
                if strict:
                    raise
                self.log_message("get_notes failed: " + error_text(e))
        elif strict:
            raise ValueError("This Live version cannot read notes from this clip")
        return notes

    def _warp_markers_from_clip(self, clip):
        markers = []
        try:
            raw = getattr(clip, "warp_markers", None)
            if not raw:
                return markers
            for m in raw:
                markers.append({
                    "beat_time": float(getattr(m, "beat_time", getattr(m, "time", 0.0))),
                    "sample_time": float(
                        getattr(m, "sample_time", getattr(m, "time", 0.0))
                    ),
                })
        except Exception as e:
            self.log_message("warp_markers read failed: " + error_text(e))
        return markers

    def _automated_params_for_device(self, device):
        automated = []
        try:
            for param in device.parameters:
                is_auto = False
                try:
                    if hasattr(param, "automation_state"):
                        is_auto = int(param.automation_state) != 0
                    elif hasattr(param, "is_automated"):
                        is_auto = bool(param.is_automated)
                except Exception:
                    continue
                if is_auto:
                    automated.append(param.name)
        except Exception:
            pass
        return automated

    # Racks nest, and a pathological project could nest deeply. Cap the walk so
    # a snapshot can never blow the stack or the payload size.
    _MAX_CHAIN_DEPTH = 4

    def _serialize_device(self, device, device_index, include_params=True, depth=0, report=None):
        info = {
            "index": device_index,
            "name": device.name,
            "class_name": device.class_name,
            "type": self._get_device_type(device),
        }
        automated = self._automated_params_for_device(device)
        if automated:
            info["automated_parameters"] = automated
            info["automation_enabled"] = True
        else:
            info["automation_enabled"] = False

        if include_params:
            params = []
            try:
                for p_index, param in enumerate(device.parameters):
                    try:
                        entry = {
                            "index": p_index,
                            "name": param.name,
                            "value": float(param.value),
                            "min": float(param.min),
                            "max": float(param.max),
                            "is_enabled": bool(getattr(param, "is_enabled", True)),
                            "is_quantized": bool(getattr(param, "is_quantized", False)),
                        }
                        if hasattr(param, "value_string"):
                            entry["value_string"] = text_type(param.value_string)
                        if hasattr(param, "automation_state"):
                            try:
                                entry["automation_state"] = int(param.automation_state)
                            except Exception:
                                pass
                        params.append(entry)
                    except Exception:
                        _omitted(report, "%s parameter %d" % (info["name"], p_index))
            except Exception as e:
                _omitted(report, "%s parameter list" % info["name"])
                self.log_message("Error reading device parameters: " + error_text(e))
            info["parameters"] = params

        # Devices inside a rack carry the actual sound design — a drum rack's
        # nested Operator, an instrument rack's filter. Without this walk a rack
        # contributes only its 8 macros and the timbral state is invisible.
        if getattr(device, "can_have_chains", False):
            if depth >= self._MAX_CHAIN_DEPTH:
                info["chains_truncated"] = True
                _omitted(report, "%s nested devices beyond depth limit" % info["name"])
            else:
                info["chains"] = self._serialize_chains(
                    device, include_params=include_params, depth=depth, report=report
                )
        return info

    def _serialize_chains(self, rack, include_params=True, depth=0, report=None):
        chains = []
        try:
            chain_lists = [("chains", getattr(rack, "chains", []))]
            returns = getattr(rack, "return_chains", None)
            if returns:
                chain_lists.append(("return_chains", returns))

            for kind, chain_list in chain_lists:
                for chain_index, chain in enumerate(chain_list):
                    entry = {
                        "index": chain_index,
                        "kind": kind,
                        "chain_name": self._safe_attr(chain, "name", text_type, ""),
                        "mute": bool(self._safe_attr(chain, "mute", bool, False)),
                        "solo": bool(self._safe_attr(chain, "solo", bool, False)),
                    }
                    try:
                        mixer = chain.mixer_device
                        entry["volume"] = float(mixer.volume.value)
                        entry["panning"] = float(mixer.panning.value)
                    except Exception:
                        _omitted(report, "%s chain %d mixer" % (rack.name, chain_index))

                    # Drum racks expose the pad's note, which is what ties a
                    # nested device back to the kick/snare/hat it voices.
                    note = self._safe_attr(chain, "out_note", int, None)
                    if note is not None:
                        entry["out_note"] = note

                    nested = []
                    try:
                        for d_i, dev in enumerate(chain.devices):
                            nested.append(
                                self._serialize_device(
                                    dev,
                                    d_i,
                                    include_params=include_params,
                                    depth=depth + 1,
                                    report=report,
                                )
                            )
                    except Exception as e:
                        _omitted(report, "%s chain %d devices" % (rack.name, chain_index))
                        self.log_message("Error reading chain devices: " + error_text(e))
                    entry["devices"] = nested
                    chains.append(entry)
        except Exception as e:
            _omitted(report, "%s chain list" % rack.name)
            self.log_message("Error serializing rack chains: " + error_text(e))
        return chains

    def _serialize_clip_common(self, clip):
        info = {
            "looping": bool(self._safe_attr(clip, "looping", bool, False)),
            "loop_start": self._safe_attr(clip, "loop_start", float, None),
            "loop_end": self._safe_attr(clip, "loop_end", float, None),
            "warping": bool(self._safe_attr(clip, "warping", bool, False)),
            "warp_mode": self._safe_attr(clip, "warp_mode", int, None),
            "gain": self._safe_attr(clip, "gain", float, None),
            "pitch_coarse": self._safe_attr(clip, "pitch_coarse", int, None),
            "pitch_fine": self._safe_attr(clip, "pitch_fine", int, None),
            "launch_mode": self._safe_attr(clip, "launch_mode", int, None),
        }
        for attr in ("file_path", "file_path_relative"):
            path = self._safe_attr(clip, attr, text_type, None)
            if path:
                info["file_path"] = path
                break
        markers = self._warp_markers_from_clip(clip)
        if markers:
            info["warp_markers"] = markers
            info["warp_marker_count"] = len(markers)
        return dict((k, v) for k, v in info.items() if v is not None)

    def _serialize_session_clip(self, clip, include_notes=True, strict=False):
        info = {
            "name": clip.name,
            "length": float(clip.length),
            "is_playing": bool(clip.is_playing),
            "is_recording": bool(getattr(clip, "is_recording", False)),
            "is_midi_clip": bool(getattr(clip, "is_midi_clip", False)),
            "is_audio_clip": bool(getattr(clip, "is_audio_clip", False)),
            "color": int(getattr(clip, "color", 0)),
        }
        info.update(self._serialize_clip_common(clip))
        if info["is_midi_clip"]:
            info.update(self._clip_type_info(clip))
        if include_notes and info["is_midi_clip"]:
            if strict and info.get("notes_may_not_match_ui"):
                raise ValueError("Cannot verify notes in this MIDI clip type")
            info["notes"] = self._notes_from_clip(clip, strict=strict)
            info["note_count"] = len(info["notes"])
        return info


    def _serialize_arrangement_clip(self, clip, include_notes=True):
        info = {
            "name": clip.name,
            "start_time": float(clip.start_time),
            "end_time": float(clip.end_time),
            "length": float(clip.length),
            "color": int(getattr(clip, "color", 0)),
            "is_midi_clip": bool(getattr(clip, "is_midi_clip", False)),
            "is_audio_clip": bool(getattr(clip, "is_audio_clip", False)),
            "is_playing": bool(getattr(clip, "is_playing", False)),
        }
        info.update(self._serialize_clip_common(clip))
        if info["is_midi_clip"]:
            info.update(self._clip_type_info(clip))
        if include_notes and info["is_midi_clip"]:
            info["notes"] = self._notes_from_clip(clip)
            info["note_count"] = len(info["notes"])
        return info


    def _serialize_sends(self, track, report=None):
        sends = []
        try:
            for i, send in enumerate(track.mixer_device.sends):
                sends.append({
                    "index": i,
                    "value": float(send.value),
                    "name": text_type(getattr(send, "name", "Send %d" % i)),
                })
        except Exception:
            _omitted(report, "%s sends" % track.name)
        return sends

    def _serialize_scenes(self, report=None):
        scenes = []
        try:
            for i, scene in enumerate(self._song.scenes):
                scenes.append({
                    "index": i,
                    "name": text_type(scene.name),
                    "tempo": self._safe_attr(scene, "tempo", float, None),
                    "is_triggered": bool(self._safe_attr(scene, "is_triggered", bool, False)),
                })
        except Exception as e:
            _omitted(report, "Session scenes")
            self.log_message("scenes serialize failed: " + error_text(e))
        return scenes

    def _serialize_cue_points(self, report=None):
        cues = []
        try:
            for cue in self._song.cue_points:
                cues.append({
                    "name": text_type(getattr(cue, "name", "")),
                    "time": float(getattr(cue, "time", 0.0)),
                })
        except Exception as e:
            _omitted(report, "Locators")
            self.log_message("cue_points serialize failed: " + error_text(e))
        return cues

    def _serialize_return_tracks(self, include_params=True, report=None):
        returns = []
        try:
            for i, track in enumerate(self._song.return_tracks):
                devices = []
                for d_i, device in enumerate(track.devices):
                    devices.append(
                        self._serialize_device(device, d_i, include_params=include_params, report=report)
                    )
                returns.append({
                    "index": i,
                    "name": track.name,
                    "mute": bool(track.mute),
                    "solo": bool(track.solo),
                    "volume": float(track.mixer_device.volume.value),
                    "panning": float(track.mixer_device.panning.value),
                    "devices": devices,
                })
                returns[-1].update(self._output_meters(track))
        except Exception as e:
            _omitted(report, "Return tracks")
            self.log_message("return_tracks serialize failed: " + error_text(e))
        return returns

    def _serialize_master_track(self, include_params=True, report=None):
        """Master chain — the bus compressor/limiter that shapes the final sound."""
        try:
            track = self._song.master_track
            devices = []
            for d_i, device in enumerate(track.devices):
                devices.append(
                    self._serialize_device(device, d_i, include_params=include_params, report=report)
                )
            result = {
                "volume": float(track.mixer_device.volume.value),
                "panning": float(track.mixer_device.panning.value),
                "devices": devices,
            }
            result.update(self._output_meters(track))
            return result
        except Exception as e:
            _omitted(report, "Master track")
            self.log_message("master_track serialize failed: " + error_text(e))
            return None

    def _get_clip_notes(self, track_index, clip_index):
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            track = self._song.tracks[track_index]
            if clip_index < 0 or clip_index >= len(track.clip_slots):
                raise IndexError("Clip index out of range")
            slot = track.clip_slots[clip_index]
            if not slot.has_clip:
                raise Exception("No clip in slot")
            clip = slot.clip
            if not getattr(clip, "is_midi_clip", False):
                raise Exception("Clip is not a MIDI clip")
            notes = self._notes_from_clip(clip, strict=True)
            result = {
                "track_index": track_index,
                "clip_index": clip_index,
                "clip_name": clip.name,
                "length": float(clip.length),
                "note_count": len(notes),
                "notes": notes,
            }
            result.update(self._clip_type_info(clip))
            return result
        except Exception as e:
            self.log_message("Error getting clip notes: " + error_text(e))
            raise


    def _get_device_parameters(self, track_index, device_index):
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            track = self._song.tracks[track_index]
            if device_index < 0 or device_index >= len(track.devices):
                raise IndexError("Device index out of range")
            device = track.devices[device_index]
            return {
                "track_index": track_index,
                "device": self._serialize_device(device, device_index, include_params=True),
            }
        except Exception as e:
            self.log_message("Error getting device parameters: " + error_text(e))
            raise

    def _get_session_snapshot(self, include_notes=True, include_params=True):
        """Full v2 project state dump for trajectory dataset recording."""
        return next(self._snapshot_parts(include_notes, include_params))

    def _checkpoint_snapshot(self, include_notes, include_params):
        """Spread Session recovery reads across display ticks. Refuse mixed Sets."""
        report = {"strict": True, "set_id": self._current_set_id(), "omissions": [], "omission_count": 0}
        epoch = self._edit_epoch
        parts = self._snapshot_parts(include_notes, include_params, report)
        def poll():
            if self._current_set_id() != report["set_id"] or self._edit_epoch != epoch:
                raise CommandFailure("stale_target", "Live changed during checkpoint. Inspect and try again.")
            if any(getattr(self._song, field, False) for field in ("is_playing", "record_mode", "session_record")):
                raise ValueError("Stop playback and recording before taking a checkpoint")
            deadline = _command_clock() + .005
            for _ in range(32):
                chunk = next(parts)
                if chunk is not None:
                    chunk.update(report)
                    return chunk
                if _command_clock() >= deadline:
                    break
            return _WAIT_FOR_TICK
        return DeferredOperation(poll, max_ticks=300)

    def _snapshot_parts(self, include_notes, include_params, report=None):
        strict = report is not None
        try:
            session = self._get_session_info()
            tracks = []
            source = list(self._song.tracks)
            identities = []
            for track_index, track in enumerate(source):
                clip_slots = []
                clips = []
                for slot_index, slot in enumerate(track.clip_slots):
                    clip_info = None
                    if slot.has_clip:
                        clip = slot.clip
                        if strict and (getattr(clip, "is_recording", False) or getattr(clip, "is_overdubbing", False)):
                            raise ValueError("A clip is recording. Stop recording before taking a checkpoint")
                        try:
                            clip_info = self._serialize_session_clip(clip, include_notes=include_notes, strict=strict)
                        except Exception as error:
                            raise CommandFailure("checkpoint_failed", "Cannot read track %d clip %d: %s" %
                                                 (track_index, slot_index, error_text(error)))
                    clip_slots.append({
                        "index": slot_index,
                        "has_clip": clip_info is not None,
                        "clip": clip_info,
                    })
                    if strict:
                        clips.append(clip if clip_info is not None else None)
                        yield None

                devices = []
                chain = list(track.devices)
                for device_index, device in enumerate(chain):
                    devices.append(
                        self._serialize_device(
                            device, device_index, include_params=include_params, report=report
                        )
                    )
                    if strict:
                        yield None

                arrangement_clips = []
                try:
                    for clip in (() if strict else getattr(track, "arrangement_clips", ())):
                        arrangement_clips.append(
                            self._serialize_arrangement_clip(
                                clip, include_notes=include_notes
                            )
                        )
                except Exception as e:
                    self.log_message(
                        "arrangement_clips unavailable on track %d: %s"
                        % (track_index, error_text(e))
                    )

                tracks.append({
                    "index": track_index,
                    "name": track.name,
                    "is_audio_track": bool(track.has_audio_input),
                    "is_midi_track": bool(track.has_midi_input),
                    "mute": bool(track.mute),
                    "solo": bool(track.solo),
                    "arm": self._safe_arm(track),
                    "volume": float(track.mixer_device.volume.value),
                    "panning": float(track.mixer_device.panning.value),
                    "sends": self._serialize_sends(track, report=report),
                    "clip_slots": clip_slots,
                    "devices": devices,
                    "arrangement_clips": arrangement_clips,
                })
                tracks[-1].update(self._output_meters(track))
                if strict:
                    identities.append((clips, chain))
                    yield None

            result = {
                "schema": "ableton_mcp_snapshot_v2",
                "session": session,
                "tracks": tracks,
                "scenes": self._serialize_scenes(report=report),
                "return_tracks": self._serialize_return_tracks(
                    include_params=include_params, report=report
                ),
                "master_track": self._serialize_master_track(
                    include_params=include_params, report=report
                ),
                "cue_points": self._serialize_cue_points(report=report),
                "include_notes": bool(include_notes),
                "include_params": bool(include_params),
            }
            if strict:
                # A user can replace a track or clip without changing its name or length.
                def unchanged(old, new):
                    if len(old) != len(new) or any(not same_live_object(a, b) for a, b in zip(old, new)):
                        raise CommandFailure("stale_target", "Set structure changed during checkpoint. Try again.")
                for track, (clips, chain) in zip(source, identities):
                    unchanged(clips, [slot.clip if slot.has_clip else None for slot in track.clip_slots])
                    unchanged(chain, track.devices)
                    yield None
                unchanged(source, self._song.tracks)
            yield result
        except Exception as e:
            self.log_message("Error getting session snapshot: " + error_text(e))
            raise

    def _set_device_parameter(self, track_index, device_index, parameter_index, value):
        try:
            if track_index < 0 or track_index >= len(self._song.tracks):
                raise IndexError("Track index out of range")
            track = self._song.tracks[track_index]
            if device_index < 0 or device_index >= len(track.devices):
                raise IndexError("Device index out of range")
            device = track.devices[device_index]
            if parameter_index < 0 or parameter_index >= len(device.parameters):
                raise IndexError("Parameter index out of range")
            param = device.parameters[parameter_index]
            value = float(value)
            if not float(param.min) <= value <= float(param.max):
                raise ValueError("Value is outside the range of parameter '{0}'".format(param.name))
            old = float(param.value)
            param.value = value
            return {
                "track_index": track_index,
                "device_index": device_index,
                "parameter_index": parameter_index,
                "name": param.name,
                "old_value": old,
                "value": float(param.value),
                "min": float(param.min),
                "max": float(param.max),
            }
        except Exception as e:
            self.log_message("Error setting device parameter: " + error_text(e))
            raise

    def get_browser_tree(self, category_type="all"):
        # A shallow preview keeps overview requests small. Open a folder with
        # get_browser_items_at_path to page through its remaining entries.
        category = None if category_type == "all" else category_type
        roots, _ = self._browser_roots(category)
        result = {"type": category_type, "available_categories": [key for key, _ in roots],
                  "categories": [], "total_folders": 0}
        for key, root in roots:
            try:
                page = self._browser_page(root, key, 0, 64 if category else 8)
            except (AttributeError, RuntimeError):
                if category:
                    raise ValueError("Browser content unavailable. Wait for Live to finish indexing")
                continue
            children = page.pop("items")
            page["children"] = children
            page["name"] = key.replace("_", " ").title()
            if page["next_offset"] is not None:
                page["has_more"] = True
            if children:
                result["total_folders"] += 1
            for child in children:
                if child["is_folder"]:
                    child["has_more"] = True
                    result["total_folders"] += 1
            result["categories"].append(page)
        return result

    def get_browser_items_at_path(self, path, offset=0, limit=20):
        offset = strict_index(offset, "offset")
        limit = strict_index(limit, "limit")
        if not 1 <= limit <= 100 or offset > 4096:
            raise ValueError("Browser limit must be 1..100 and offset 0..4096. Narrow the folder or use search_browser")
        return self._browser_page(self._browser_path(path), path, offset, limit)

    def _browser_page(self, item, path, offset, limit):
        from itertools import islice

        page = self._browser_record(item, path)
        page.update({"path": path, "items": [], "next_offset": None})
        for child in islice(self._browser_children(item), offset, offset + limit + 1):
            if len(page["items"]) == limit:
                if offset + limit <= 4096:
                    page["next_offset"] = offset + limit
                else:
                    page["truncated"] = True
                    page["reason"] = "Offset limit reached. Narrow the folder or use search_browser"
                break
            child_path = path.rstrip("/") + "/" + self._browser_text(child.name)
            page["items"].append(self._browser_record(child, child_path))
        return page
