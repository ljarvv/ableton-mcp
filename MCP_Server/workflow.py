"""Session, meter and routing tools for the local profile."""
from typing import Literal

from mcp.server.fastmcp.exceptions import ToolError
from pydantic import StrictInt


def register(mcp, send, compact):
    @mcp.tool()
    async def scenes(action: Literal["list", "create", "duplicate", "rename", "fire"] = "list",
                     scene_index: StrictInt = 0, name: str | None = None, limit: StrictInt = 16):
        """List Session scenes from scene_index, append, duplicate, rename or launch. Disarm before fire."""
        if action == "create":
            r = await send("edit_structure", action="create_scene", name=name)
        else:
            page = await send("get_scenes", offset=scene_index, limit=limit if action == "list" else 1)
            if action == "list":
                return compact(count=page["count"], scenes=[[s["scene_index"], s["name"]] for s in page["scenes"]],
                               next_offset=page.get("next_offset"))
            if not page["scenes"]:
                raise ToolError("Scene index out of range")
            args = dict(scene_index=scene_index, scene_id=page["scenes"][0]["target_id"])
            if action == "fire":
                return compact(**await send("fire_scene", **args))
            if action == "rename" and name is None:
                raise ToolError("Specify the new scene name")
            r = await send("edit_structure", action=action + "_scene", name=name, **args)
        return compact(scene_index=r["scene_index"], name=r["name"])

    @mcp.tool()
    async def copy_clip(track_index: StrictInt, clip_index: StrictInt, destination_index: StrictInt):
        """Copy a Session clip into an empty slot on the same track for variations."""
        source = await send("get_target_identity", track_index=track_index, clip_index=clip_index)
        if not source["clip"]:
            raise ToolError("Source slot is empty")
        dest = await send("get_target_identity", track_index=track_index, clip_index=destination_index)
        if dest["clip"] or dest["target_id"] != source["target_id"]:
            raise ToolError("Destination occupied or track changed. Inspect the track again.")
        r = await send("edit_structure", action="duplicate_clip", track_index=track_index,
                       target_id=source["target_id"], clip_index=clip_index, clip_id=source["clip"]["target_id"],
                       destination_index=destination_index, destination_slot_id=dest["slot_id"])
        return compact(track_index=track_index, clip_index=destination_index, name=r["name"])

    @mcp.tool()
    async def song_settings(meter: list[StrictInt] | None = None, metronome: bool | None = None,
                            groove_amount: float | None = None):
        """Read settings or change global meter [7,8], metronome or groove amount (0–1.31) if available."""
        params = {}
        if meter is not None:
            if len(meter) != 2:
                raise ToolError("Supply [numerator,denominator]")
            params.update(signature_numerator=meter[0], signature_denominator=meter[1])
        if metronome is not None:
            params["metronome"] = metronome
        if groove_amount is not None:
            params["groove_amount"] = groove_amount
        r = await send("set_song_settings" if params else "get_transport", **params)
        return compact(tempo=r["tempo"], meter=[r["signature_numerator"], r["signature_denominator"]],
                       metronome=r.get("metronome"), groove_amount=r.get("groove_amount"))

    @mcp.tool()
    async def routing(track_index: StrictInt, field: Literal["input_type", "input_channel", "output_type", "output_channel"],
                      choice: str | None = None, edit_key: list[str] | None = None,
                      offset: StrictInt = 0, limit: StrictInt = 16):
        """List track I/O. Set one exact choice with its edit_key while stopped. Reread channels after changing type."""
        if offset < 0 or not 1 <= limit <= 64:
            raise ToolError("Use a nonnegative offset and limit 1–64")
        if choice is not None:
            if not edit_key or len(edit_key) != 3 or edit_key[1] != field:
                raise ToolError("Read routing first and supply the edit_key")
            r = await send("set_track_routing", track_index=track_index, target_id=edit_key[0],
                           expected_type=edit_key[2], **{field: choice})
            return compact(track_index=track_index, **{field: r[field]})
        r = await send("get_track_routing", track_index=track_index)
        if field in r.get("unavailable", {}):
            raise ToolError(f"{field} unavailable for this track. Check Live's I/O panel.")
        options = r["available_" + field]
        end = offset + limit
        current_type = r[field.split("_")[0] + "_type"]
        return compact(name=r["name"], current=r[field], options=options[offset:end],
                       edit_key=[r["target_id"], field, current_type] if current_type is not None else None,
                       next_offset=end if end < len(options) else None)
