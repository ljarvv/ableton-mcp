"""Read-only check using the exact client configuration produced by setup."""
import asyncio
import json
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from MCP_Server.remote_script_install import EXPECTED_REMOTE_SCRIPT_VERSION


PRODUCTION_TOOLS = {
    "write_arrangement_section", "automate_section", "humanize_performance", "analyze_performance",
    "verify_production", "find_sound", "create_instrument_track", "design_sound",
}


async def check():
    root = Path(__file__).resolve().parents[1]
    launch = json.loads((root / "ableton9.mcp.json").read_text(encoding="utf8"))["mcpServers"]["ableton9"]
    if Path(launch["command"]) != root / ".live9" / "Scripts" / "python.exe" or launch["args"] != [
        "-I", "-m", "MCP_Server.live9"
    ]:
        raise SystemExit("Client settings moved or changed. Run Setup-Live9.cmd again.")
    async with stdio_client(StdioServerParameters(**launch)) as streams:
        async with ClientSession(*streams) as session:
            await session.initialize()
            catalog = {t.name for t in (await session.list_tools()).tools}
            print(len(catalog), "MCP tools")
            if not PRODUCTION_TOOLS.issubset(catalog):
                raise SystemExit("Production tools missing. Run Setup-Live9.cmd from this checkout.")
            current = False
            for tool in ("get_remote_script_info", "get_session_info"):
                result = await session.call_tool(tool, {})
                print(result.content[0].text)
                if result.isError:
                    return 1
                if tool == "get_remote_script_info":
                    current = json.loads(result.content[0].text)["version"] == EXPECTED_REMOTE_SCRIPT_VERSION
            if not current:
                print("Inspection only. Save your work and restart Live to load the installed update.")
                print("If the version still differs, close Live, run Setup-Live9.cmd and reopen Live and your client.")
                return 2
            print("Matching server and Control Surface. No edits requested.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(check()))
