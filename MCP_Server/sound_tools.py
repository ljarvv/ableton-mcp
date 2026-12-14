"""Focused device, plug-in and Session envelope tools for the Live 9 profile."""
from typing import Any, Literal

from mcp.server.fastmcp.exceptions import ToolError
from pydantic import StrictBool, StrictFloat, StrictInt


TrackType = Literal["track", "return", "master"]


def register(mcp, send, compact):
    @mcp.tool()
    async def list_devices(track_index: StrictInt, path: list[StrictInt] | None = None,
                           track_type: TrackType = "track", offset: int = 0, limit: int = 12):
        """List devices on a track, return or master (index 0). Path [rack] lists chains, [rack,chain] their devices. Nest to four racks."""
        return compact(**await send("get_device_page", track_index=track_index, track_type=track_type,
                                    path=path, offset=offset, limit=limit))

    @mcp.tool()
    async def rack_chain(track_index: StrictInt, path: list[StrictInt], track_type: TrackType = "track",
                         edit_key: list[str] | None = None, mute: StrictBool | None = None,
                         solo: StrictBool | None = None, volume: StrictFloat | None = None,
                         panning: StrictFloat | None = None):
        """Read a [rack,chain] path from list_devices or drum_pads. Reuse edit_key to mix it. Volume 0–1, pan -1..1."""
        if len(path) < 2 or len(path) % 2:
            raise ToolError("Use a path ending in a chain index, e.g. [rack,chain]")
        target = dict(track_index=track_index, track_type=track_type, device_path=path[:-1], chain_index=path[-1])
        if any(v is not None for v in (mute, solo, volume, panning)):
            if not edit_key or len(edit_key) != 3:
                raise ToolError("Read rack_chain first and supply its edit_key")
            r = await send("set_rack_chain", **target, target_id=edit_key[0], device_id=edit_key[1],
                           chain_id=edit_key[2], mute=mute, solo=solo, volume=volume, panning=panning)
            edit_key = None
        else:
            r = await send("get_rack_chain", **target)
            edit_key = [r["track_id"], r["device_id"], r["target_id"]]
        return compact(path=path, name=r["name"], mute=r["mute"], solo=r["solo"],
                       volume=r.get("volume"), panning=r.get("panning"), edit_key=edit_key)

    @mcp.tool()
    async def set_device_patch(track_index: StrictInt, device_path: list[StrictInt], edit_key: list[str],
                               changes: list[list[Any]], track_type: TrackType = "track"):
        """Use get_device_parameters edit_key and 1–32 [index,exact_name,raw_value] rows. Rejects automated controls."""
        if len(edit_key) != 2:
            raise ToolError("Pass the edit_key from get_device_parameters")
        return compact(**await send("set_device_patch", track_index=track_index, track_type=track_type,
                                    device_path=device_path, target_id=edit_key[0], device_id=edit_key[1],
                                    changes=changes))

    @mcp.tool()
    async def plugin_presets(track_index: StrictInt, device_path: list[StrictInt], query: str = "",
                             track_type: TrackType = "track", offset: int = 0, limit: int = 12):
        """Search exposed plug-in programs [index,name]. Follow next_offset even on empty pages."""
        return compact(**await send("get_plugin_presets", track_index=track_index, track_type=track_type,
                                    device_path=device_path, query=query, offset=offset, limit=limit))

    @mcp.tool()
    async def select_plugin_preset(track_index: StrictInt, device_path: list[StrictInt],
                                   edit_key: list[str | StrictInt], preset_index: StrictInt, preset_name: str,
                                   replace_patch: StrictBool = False, track_type: TrackType = "track"):
        """Use plugin_presets edit_key, index and exact name. Set replace_patch only with permission to lose current patch edits."""
        if len(edit_key) != 3 or type(edit_key[2]) is not int:
            raise ToolError("Pass the edit_key from plugin_presets")
        return compact(**await send("set_plugin_preset", track_index=track_index, track_type=track_type,
                                    device_path=device_path, target_id=edit_key[0], device_id=edit_key[1],
                                    expected_index=edit_key[2], preset_index=preset_index, preset_name=preset_name,
                                    replace_patch=replace_patch))

    @mcp.tool()
    async def get_clip_automation(track_index: StrictInt, clip_index: StrictInt, device_path: list[StrictInt],
                                  parameter_index: StrictInt, beats: list[Any] | None = None):
        """Sample a Session envelope at 1–64 clip beats. Use device_path=[] for mixer (0 volume, 1 pan, 2+ sends). Returns samples and edit_key."""
        send_control = not device_path and parameter_index >= 2
        r = await send("get_clip_automation", track_index=track_index, clip_index=clip_index,
                       device_path=device_path, parameter_index=parameter_index, beats=beats,
                       with_status=True if send_control else None)
        if send_control and r.get("return_id"):
            r["edit_key"].append(r.pop("return_id"))
        return compact(**r)

    @mcp.tool()
    async def write_clip_automation(track_index: StrictInt, clip_index: StrictInt, device_path: list[StrictInt],
                                    parameter_index: StrictInt, edit_key: list[str], steps: list[list[Any]],
                                    overwrite: StrictBool = False):
        """Reuse get_clip_automation path, index and edit_key. Insert 1–32 ordered [beat,length,raw_value] steps. Overwrite only with permission. Inspect after errors."""
        send_control = not device_path and parameter_index >= 2
        if len(edit_key) != (5 if send_control else 4):
            raise ToolError("Pass the edit_key from get_clip_automation")
        return compact(**await send("write_clip_automation", track_index=track_index, clip_index=clip_index,
                                    device_path=device_path, parameter_index=parameter_index, target_id=edit_key[0],
                                    device_id=edit_key[1], clip_id=edit_key[2], parameter_id=edit_key[3],
                                    steps=steps, overwrite=overwrite,
                                    expected_return_id=edit_key[4] if send_control else None))
