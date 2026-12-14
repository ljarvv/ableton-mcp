"""Upstream TCP connection shared by compact and full MCP tools."""
import json
import logging
import os
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict

ABLETON_HOST = os.environ.get("ABLETON_HOST", "127.0.0.1")
ABLETON_PORT = int(os.environ.get("ABLETON_PORT", "9877"))
logger = logging.getLogger("AbletonMCPServer")


class AbletonCommandError(Exception):
    """A valid command error response; the socket remains usable."""

    def __init__(self, message, error=None):
        super().__init__(message)
        self.error = error or {}


@dataclass
class AbletonConnection:
    host: str
    port: int
    sock: socket.socket = None
    _response_lf: bool = field(default=False, init=False, repr=False)

    # One socket, several threads: tool calls run on the MCP worker while the
    # passive poller drains events on its own thread. Serialise so their
    # sendall/recv pairs cannot interleave.
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def connect(self) -> bool:
        """Connect to the Ableton Remote Script socket server"""
        if self.sock:
            return True

        try:
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.sock.settimeout(5.0)
            self.sock.connect((self.host, self.port))
            logger.info(f"Connected to Ableton at {self.host}:{self.port}")
            return True
        except Exception as e:
            logger.error(f"Failed to connect to Ableton at {self.host}:{self.port}: {str(e)}")
            self.disconnect()
            return False

    def disconnect(self):
        """Disconnect from the Ableton Remote Script"""
        with self._lock:
            self._response_lf = False
            if self.sock:
                try:
                    self.sock.close()
                except Exception as e:
                    logger.error(f"Error disconnecting from Ableton: {str(e)}")
                finally:
                    self.sock = None

    def receive_full_response(self, sock, buffer_size=8192):
        """Collect exactly one response. Decode and parse only after the boundary."""
        data = bytearray()
        depth = 0
        quoted = escaped = False
        timeout = sock.gettimeout() if hasattr(sock, "gettimeout") else None
        deadline = time.monotonic() + timeout if timeout else None
        while True:
            if deadline:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise socket.timeout("Response deadline exceeded")
                sock.settimeout(remaining)
            chunk = sock.recv(buffer_size)
            if not chunk:
                raise ConnectionError("Connection closed before receiving a complete response")
            data.extend(chunk)
            if len(data) > 16 * 1024 * 1024 + int(self._response_lf):
                raise ValueError("Response exceeds 16 MiB. Request a smaller page.")
            if self._response_lf:
                if b"\n" not in chunk:
                    continue
                if chunk.index(b"\n") != len(chunk) - 1:
                    raise ValueError("Unexpected data after Live response")
                data.pop()
            else:
                # Legacy Live scripts send a single JSON object without a delimiter.
                # JSON punctuation is ASCII and never part of a UTF-8 continuation.
                for byte in chunk:
                    if escaped:
                        escaped = False
                    elif quoted and byte == 92:   # backslash
                        escaped = True
                    elif byte == 34:              # double quote
                        quoted = not quoted
                    elif not quoted and byte == 123:
                        depth += 1
                    elif not quoted and byte == 125:
                        depth -= 1
                if depth or quoted:
                    continue
                if not data.strip():
                    continue
            if deadline:
                sock.settimeout(timeout)
            return bytes(data)

    def send_command(self, command_type: str, params: Dict[str, Any] = None) -> Dict[str, Any]:
        """Send a command to Ableton and return the response.

        Serialised on ``self._lock``: the request and its response are one
        indivisible exchange on a shared socket. Holding the lock across the
        whole round-trip (including reconnect) is what keeps a concurrent
        caller from reading someone else's reply.
        """
        with self._lock:
            return self._send_command_locked(command_type, params)

    def _send_command_locked(self, command_type: str, params: Dict[str, Any] = None) -> Dict[str, Any]:
        if not self.sock and not self.connect():
            raise ConnectionError(f"Open Live and select AbletonMCP in MIDI preferences. No reply at {self.host}:{self.port}.")

        command = {
            "type": command_type,
            "params": params or {}
        }
        if self._response_lf:
            command["response_frame"] = "lf"

        # Check if this is a state-modifying command
        is_modifying_command = command_type in [
            "create_midi_track", "create_audio_track", "set_track_name",
            "edit_structure", "modify_notes", "set_track_mixer", "load_browser_item",
            "set_device_parameter_value", "set_song_settings", "stop_all_clips",
            "set_track_routing", "fire_scene", "preview_browser", "edit_simpler",
            "set_device_patch", "set_plugin_preset", "write_clip_automation",
            "create_clip", "create_audio_clip", "add_notes_to_clip", "set_clip_name",
            "delete_clip",
            "clear_notes_from_clip",
            "set_tempo", "fire_clip", "stop_clip", "set_device_parameter",
            "start_playback", "stop_playback", "load_instrument_or_effect",
            # Arrangement view commands
            "switch_to_arrangement_view", "set_current_song_time",
            "duplicate_session_clip_to_arrangement",
            "create_locator"
        ]

        # Commands whose work on Live's main thread can take noticeably longer
        # than the default modifying-command budget (e.g. importing/decoding a
        # large audio file). Give them a wider socket timeout so we don't time
        # out before the Remote Script's own queue does.
        long_running_commands = {"create_audio_clip": 65.0}
        if command_type == "get_session_snapshot" and params and params.get("strict") is True:
            long_running_commands[command_type] = 65.0

        try:
            # Set timeout based on command type
            if command_type in long_running_commands:
                timeout = long_running_commands[command_type]
            else:
                timeout = 15.0 if is_modifying_command else 10.0
            self.sock.settimeout(timeout)
            frame = json.dumps(command, allow_nan=False, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            if len(frame) + 1 > 16 * 1024 * 1024:
                raise ValueError("Request too large. Use smaller batches.")
            self.sock.sendall(frame + b"\n")

            # Receive the response
            response_data = self.receive_full_response(self.sock)

            # Parse the response
            response = json.loads(response_data.decode('utf-8'))
            if not isinstance(response, dict) or response.get("status") not in ("success", "error"):
                raise ValueError("Invalid response envelope from Live")

            if response.get("status") == "error":
                logger.error(f"Ableton error: {response.get('message')}")
                raise AbletonCommandError(response.get("message", "Unknown error from Ableton"), response.get("error"))

            result = response.get("result", {})
            if command_type == "get_script_info":
                self._response_lf = isinstance(result, dict) and result.get("response_frame") == "lf"
            return result
        except AbletonCommandError:
            raise
        except socket.timeout:
            logger.error("Socket timeout while waiting for response from Ableton")
            self.disconnect()
            raise TimeoutError("Live timed out. Inspect the Set before retrying an edit. Its outcome is unknown.")
        except (ConnectionError, BrokenPipeError, ConnectionResetError) as e:
            logger.error(f"Socket connection error: {str(e)}")
            self.disconnect()
            raise ConnectionError(f"Connection to Ableton lost: {e}. Check the Set before retrying an edit.")
        except json.JSONDecodeError as e:
            logger.error(f"Invalid JSON response from Ableton: {str(e)}")
            self.disconnect()
            raise Exception(f"Invalid response from Ableton: {str(e)}")
        except Exception as e:
            logger.error(f"Error communicating with Ableton: {str(e)}")
            self.disconnect()
            raise Exception(f"Communication error with Ableton: {str(e)}")
