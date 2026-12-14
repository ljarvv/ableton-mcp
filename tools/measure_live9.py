"""Read-only tool response comparison on one Session clip and device."""
import argparse
import asyncio
import json

from MCP_Server import live9


async def measure(track_index, clip_index, device_index):
    try:
        import tiktoken
        tokenizer = tiktoken.get_encoding("o200k_base")
    except ImportError:
        tokenizer = None

    def size(message):
        if tokenizer:
            return len(tokenizer.encode_ordinary(message))
        return len(message.encode("utf-8"))

    print("o200k_base tokens" if tokenizer else "UTF-8 bytes", "(full -> compact)")
    tools = await live9.mcp.list_tools()
    catalog = [t.model_dump(mode="json", exclude_none=True) for t in tools]
    print(len(tools), "tool definitions", size(json.dumps(catalog, separators=(",", ":"))))
    track = dict(track_index=track_index)
    clip = dict(track, clip_index=clip_index)
    device = dict(track, device_index=device_index)
    # b13266a's four read tools format these results with json.dumps(indent=2).
    # Use the very same Live host for both profiles. Never load a second script.
    for command, params, tool in [
        ("get_session_info", {}, live9.get_session_info),
        ("get_track_info", track, live9.get_track_info),
        ("get_clip_notes", clip, live9.get_notes),
        ("get_device_parameters", device, live9.get_device_parameters),
    ]:
        raw = await live9.send(command, **params)
        full = json.dumps(raw, indent=2)
        small = await tool(**params)
        print(command, size(full), "->", size(small))
        if command == "get_device_parameters":
            one = await tool(**params, offset=2, limit=1)
            print("parameter index 2", size(full), "->", size(one))
        if command == "get_clip_notes":
            keys = ("pitch", "start_time", "duration", "velocity")
            rows = [[note[k] for k in keys] + ([True] if note["mute"] else []) for note in raw["notes"]]
            original = [dict(zip(keys + ("mute",), row)) for row in rows]
            print("batch write arguments (not sent)", size(live9.compact(**clip, notes=original)),
                  "->", size(live9.compact(**clip, notes=rows)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("track", type=int)
    parser.add_argument("--clip", type=int, default=0)
    parser.add_argument("--device", type=int, default=0)
    args = parser.parse_args()
    try:
        asyncio.run(measure(args.track, args.clip, args.device))
    finally:
        live9.connection.disconnect()
