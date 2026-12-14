"""Optional offline test. Run python tests/py27_stdio_smoke.py /path/to/python2.7

Use the checkout's Python 3 environment with MCP installed. Two child processes
run the actual stdio server and a Python 2.7 Control Surface with fake Live objects.
"""
import argparse
import asyncio
import json
import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# The Python 2 child imports only local fixtures, the Remote Script and stdlib.
STUB = r"""
import sys, threading, types
if sys.version_info[:2] != (2, 7):
    raise SystemExit("The stub needs an explicit Python 2.7 executable")
sys.path.insert(0, 'tests')
from py27_bridge_smoke import ControlSurface, Clip, Track, Song, on_main_thread
sys.modules['_Framework'] = types.ModuleType('_Framework')
module = types.ModuleType('_Framework.ControlSurface')
module.ControlSurface = ControlSurface
sys.modules[module.__name__] = module
import AbletonMCP_Remote_Script as bridge
bridge.HOST, bridge.DEFAULT_PORT = '127.0.0.1', 0
bridge.load_safety_config = lambda: bridge.validate_safety_config({})

class EmptySlot(object):
    has_clip = False
    def create_clip(self, length):
        on_main_thread()
        self.has_clip = True
        self.clip = Clip()
        self.clip.length = self.clip.loop_end = length
        self.clip.start_marker = self.clip.loop_start = 0

Clip.is_recording = False
Clip.select_all_notes = Clip.deselect_all_notes = on_main_thread
Clip.get_selected_notes = lambda self: self.notes
Song.name = sys.argv[1]
Song.tracks = [Track(), Track()]
for track, name in zip(Song.tracks, ('Drums', 'Keys')):
    track.name, track.clip_slots = name, [EmptySlot()]

class Plugin(object):
    name, class_name = "Test VST", "PluginDevice"
    presets = [u"Init", u"D\u00fcsseldorf", u"Delay"]
    selected_preset_index = 0
    parameters = []

Song.tracks[1].devices = [Plugin()]
surface = bridge.create_instance(None)
stop = threading.Event()
def wait_for_eof():
    sys.stdin.read()
    stop.set()
threading.Thread(target=wait_for_eof).start()
try:
    assert surface.running and surface.server.getsockname()[0] == '127.0.0.1'
    print(surface.server.getsockname()[1])
    sys.stdout.flush()
    while not stop.wait(.01):
        surface.update_display()
finally:
    surface.disconnect()
"""


async def exercise(port, home, marker):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(
        command=sys.executable, args=["-B", "-m", "MCP_Server.live9"], cwd=str(ROOT),
        env=dict(home, ABLETON_HOST="127.0.0.1", ABLETON_PORT=str(port)),
    )
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        await session.initialize()

        async def call(tool, error=False, **args):
            reply = await session.call_tool(tool, args)
            text = reply.content[0].text
            assert reply.isError is error, (tool, text)
            return text if error else json.loads(text)

        info = await call("get_remote_script_info")
        song = await call("get_session_info")
        if song.get("name") != marker or song["tracks"] != 2 or not info["python"].startswith("2.7."):
            raise RuntimeError("Refusing edits outside the isolated two-track stub")
        assert "update_available" not in info
        plugin = dict(track_index=1, device_path=[0])
        programs = await call("plugin_presets", **plugin, query="Düss", limit=1)
        assert programs["count"] == 3 and programs["presets"] == [[1, "Düsseldorf"]]
        assert programs["selected_name"] == "Init"
        edit = dict(**plugin, edit_key=programs["edit_key"], preset_index=1,
                    preset_name="Düsseldorf", replace_patch=True)
        selected = await call("select_plugin_preset", **edit)
        assert selected["verified"] and selected["selected"] == 1
        assert "stale_target" in await call("select_plugin_preset", error=True, **edit)
        restored = await call("select_plugin_preset", **plugin, edit_key=selected["edit_key"],
                              preset_index=programs["selected"], preset_name=programs["selected_name"],
                              replace_patch=True)
        assert restored["verified"] and restored["edit_key"] == programs["edit_key"]
        lead = "Café 音"
        plan = await call("write_arrangement_section", clip_index=0, beats=4., parts=[
            dict(track_index=0, name="Drums", lanes={"38": "X..."}),
            dict(track_index=1, name=lead, notes=[[61, .125, .25, 81], [64, .375, 1., 88]]),
        ])
        result = await call("write_arrangement_section", commit=plan["commit"])
        assert result["verified_notes"] == 6
        target = dict(track_index=1, clip_index=0)
        key = (await call("get_notes", **target))["edit_key"]
        batch = dict(**target, edit_key=key, notes=[[68, 3., .5, 93]])
        appended = await call("add_notes_to_clip", **batch)
        stale = await call("add_notes_to_clip", error=True, **batch)
        assert appended["verified"] and "stale_target" in stale
        report = await call("verify_production", track_indices=[0, 1], clip_index=0,
                            expected_notes={"0": 4, "1": 3})
        assert not report["issues"]
        checkpoint = await call("save_checkpoint", label="Stub")
        assert checkpoint["status"] == "checked" and checkpoint["notes"] == 7
        path = Path(checkpoint["checkpoint"]).resolve()
        assert path.is_relative_to(Path(home["HOME"]).resolve())
        data = json.loads(path.read_bytes())
        assert data["tracks"][1]["clip_slots"][0]["clip"]["name"] == lead
        progress = Path(home["LOCALAPPDATA"]) / "AbletonMCP" / "production.jsonl"
        entries = [json.loads(line) for line in progress.read_bytes().splitlines()]
        assert entries[0]["event"] == "attempt" and entries[-1]["event"] == "complete"
        assert [e["track_index"] for e in entries if e["event"] == "add_notes_to_clip"] == [0, 1]
        assert lead not in progress.read_text(encoding="utf8")
        return info["python"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("python27", nargs="?", type=Path)
    args = parser.parse_args()
    if not args.python27:
        print("SKIP. Supply a Python 2.7 executable path to run the isolated stdio smoke test.")
        return
    if not args.python27.is_file():
        parser.error("Supply an explicit path to the Python 2.7 executable")
    marker = secrets.token_hex(16)
    with tempfile.TemporaryDirectory() as tmp:
        keys = ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TMPDIR", "TEMP", "TMP")
        home = dict.fromkeys(keys, tmp)
        # Windows needs SystemRoot to initialize the UUID provider.
        home.update({k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "PATH") if k in os.environ})
        command = [str(args.python27.resolve()), "-B", "-E", "-S", "-c", STUB, marker]
        with subprocess.Popen(command, cwd=ROOT, env=home, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as stub:
            try:
                port = int(stub.stdout.readline() or 0)
                if not 0 < port <= 65535 or port == 9877:
                    raise RuntimeError("Stub failed to acquire a private ephemeral port")
                version = asyncio.run(asyncio.wait_for(exercise(port, home, marker), timeout=45))
            finally:
                stub.stdin.close()
                try:
                    stub.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    stub.kill()
                    raise
            assert stub.returncode == 0
    print(f"PASS stdio -> TCP -> Python {version} (stub Live), two-track commit, guarded append, "
          "stale key rejected, 7 notes verified, Unicode checkpoint and preset round trip")


if __name__ == "__main__":
    main()
