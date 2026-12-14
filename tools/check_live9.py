"""Read-only check using the exact client configuration produced by setup."""
import asyncio
import json
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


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
            print(len((await session.list_tools()).tools), "MCP tools")
            for tool in ("get_remote_script_info", "get_session_info"):
                result = await session.call_tool(tool, {})
                print(result.content[0].text)
                if result.isError:
                    return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(check()))
