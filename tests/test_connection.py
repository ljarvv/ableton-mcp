"""Socket response regressions; no Live instance or network is required."""

import json
import socket

import pytest

from MCP_Server.server import AbletonConnection


class ResponseSocket:
    def __init__(self, chunks):
        self.chunks = iter(chunks)
        self.timeouts = []
        self.closed = False
        self.commands = []
        self.timeout = None
        self.response_delay = 0.0

    def connect(self, address):
        pass

    def settimeout(self, timeout):
        self.timeouts.append(timeout)
        self.timeout = timeout

    def sendall(self, data):
        self.commands.append(json.loads(data))

    def recv(self, size):
        if self.timeout is not None and self.response_delay > self.timeout:
            raise socket.timeout("Response exceeds configured timeout")
        chunk = next(self.chunks, b"")
        if isinstance(chunk, Exception):
            raise chunk
        return chunk

    def close(self):
        self.closed = True


def response_bytes(result):
    return json.dumps({"status": "success", "result": result},
                      ensure_ascii=False).encode("utf-8")


@pytest.mark.parametrize("command,timeout", [
    ("get_session_info", 10.0),
    ("set_tempo", 15.0),
    ("create_audio_clip", 65.0),
])
def test_response_preserves_command_timeout(command, timeout):
    sock = ResponseSocket([response_bytes({"complete": True})])
    connection = AbletonConnection("localhost", 9877, sock=sock)

    assert connection.send_command(command) == {"complete": True}
    assert sock.timeout == timeout


def test_audio_import_can_reply_after_fifteen_seconds():
    sock = ResponseSocket([response_bytes({"complete": True})])
    sock.response_delay = 20.0
    connection = AbletonConnection("localhost", 9877, sock=sock)

    assert connection.send_command("create_audio_clip") == {"complete": True}


@pytest.mark.parametrize("strict,timeout", [(True, 65.), (False, 10.)])
def test_strict_checkpoint_has_time_for_multiple_display_ticks(strict, timeout):
    sock = ResponseSocket([response_bytes({"strict": strict})])
    sock.response_delay = 60. if strict else 0.
    connection = AbletonConnection("localhost", 9877, sock=sock)
    assert connection.send_command("get_session_snapshot", {"strict": strict}) == {"strict": strict}
    assert sock.timeout == timeout


def test_response_split_inside_utf8_character_is_received():
    payload = response_bytes({"name": "café"})
    split = payload.index(b"\xc3") + 1
    sock = ResponseSocket([payload[:split], payload[split:]])
    connection = AbletonConnection("localhost", 9877, sock=sock)

    assert connection.send_command("get_track_info") == {"name": "café"}
    assert not sock.closed


@pytest.mark.parametrize("failure", [
    socket.timeout("late reply"),
    ConnectionResetError("reset"),
    b"",
])
def test_incomplete_response_closes_socket_before_next_command(failure, monkeypatch):
    previous_socket = ResponseSocket([b'{"status":', failure])
    connection = AbletonConnection("localhost", 9877, sock=previous_socket)

    with pytest.raises(Exception):
        connection.send_command("get_session_info")

    assert previous_socket.closed
    assert connection.sock is None

    replacement_socket = ResponseSocket([response_bytes({"tempo": 120})])
    monkeypatch.setattr(socket, "socket", lambda *args: replacement_socket)
    assert connection.send_command("get_session_info") == {"tempo": 120}


def test_invalid_utf8_closes_socket_without_waiting_for_more_data():
    sock = ResponseSocket([b'{"status":"success","result":"\xff"}'])
    connection = AbletonConnection("localhost", 9877, sock=sock)

    with pytest.raises(Exception, match="invalid start byte"):
        connection.send_command("get_track_info")

    assert sock.closed
    assert connection.sock is None


def test_failed_connect_closes_created_socket(monkeypatch):
    sock = ResponseSocket([])

    def refuse_connection(address):
        raise ConnectionRefusedError("Live is unavailable")

    sock.connect = refuse_connection
    monkeypatch.setattr(socket, "socket", lambda *args: sock)
    connection = AbletonConnection("localhost", 9877)

    assert not connection.connect()
    assert sock.closed
    assert connection.sock is None


@pytest.mark.parametrize("payload", [b'{bad json}', b'[]', b'null'])
def test_malformed_response_closes_socket_and_can_reconnect(payload, monkeypatch):
    sock = ResponseSocket([payload])
    connection = AbletonConnection("localhost", 9877, sock=sock)
    with pytest.raises(Exception):
        connection.send_command("get_session_info")
    assert sock.closed
    assert connection.sock is None
    replacement = ResponseSocket([response_bytes({"tempo": 120})])
    monkeypatch.setattr(socket, "socket", lambda *args: replacement)
    assert connection.send_command("get_session_info") == {"tempo": 120}


def test_json_response_fragmented_byte_by_byte():
    payload = response_bytes({"name": "café", "tempo": 120})
    sock = ResponseSocket([payload[i:i + 1] for i in range(len(payload))])
    connection = AbletonConnection("localhost", 9877, sock=sock)
    assert connection.send_command("get_session_info") == {"name": "café", "tempo": 120}
    assert len(sock.commands) == 1


def test_command_error_keeps_socket_for_next_request():
    from MCP_Server.server import AbletonCommandError
    sock = ResponseSocket([b'{"status":"error","message":"Invalid value"}', response_bytes({"tempo": 120})])
    connection = AbletonConnection("localhost", 9877, sock=sock)
    with pytest.raises(AbletonCommandError, match="Invalid value"):
        connection.send_command("set_tempo")
    assert not sock.closed
    assert connection.send_command("get_session_info") == {"tempo": 120}


@pytest.mark.parametrize("framed", [False, True])
def test_fragmented_large_reply_parsed_once_with_or_without_handshake(framed, monkeypatch):
    from MCP_Server import bridge
    handshake = {"response_frame": "lf"} if framed else {}
    expected = {"entries": [{"name": 'Escaped }\\"{ 東京\nline'}] * 1800}
    frame = response_bytes(expected)
    sock = ResponseSocket([response_bytes(handshake)] + [frame[k:k + 37] for k in range(0, len(frame), 37)]
                          + ([b"\n"] if framed else []))
    connection = AbletonConnection("localhost", 9877, sock=sock)
    connection.send_command("get_script_info")
    parses = []
    parse = json.loads
    def loads(text):
        if isinstance(text, str):
            parses.append(len(text))
        return parse(text)
    monkeypatch.setattr(bridge.json, "loads", loads)
    assert connection.send_command("get_session_snapshot") == expected
    assert len(parses) == 1
    assert ("response_frame" in sock.commands[-1]) == framed
    connection.disconnect()
    assert not connection._response_lf


def test_negotiated_framing_rejects_unsolicited_trailing_data():
    sock = ResponseSocket([response_bytes({"response_frame": "lf"}), response_bytes({}) + b"\n{}"])
    connection = AbletonConnection("localhost", 9877, sock=sock)
    connection.send_command("get_script_info")
    with pytest.raises(Exception, match="Unexpected data"):
        connection.send_command("get_session_info")
    assert sock.closed and not connection._response_lf


def test_negotiated_error_consumes_terminator_before_next_success():
    from MCP_Server.bridge import AbletonCommandError
    payload = json.dumps({"status": "error", "message": "Erreur Café 音"},
                         ensure_ascii=False).encode("utf-8")
    sock = ResponseSocket([response_bytes({"response_frame": "lf"}), payload, b"\n", response_bytes({}) + b"\n"])
    connection = AbletonConnection("localhost", 9877, sock=sock)
    connection.send_command("get_script_info")
    with pytest.raises(AbletonCommandError, match="Erreur Café 音"):
        connection.send_command("get_session_snapshot", {"strict": True})
    assert connection.send_command("get_session_info") == {}
    assert not sock.closed and connection._response_lf
