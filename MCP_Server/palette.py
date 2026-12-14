"""Small Live 9 tools for auditioning sounds and inspecting actual drum kits."""
from typing import Literal


def register(mcp, send, compact):
    @mcp.tool()
    async def preview_browser(action: Literal["preview", "stop"], uri: str | None = None):
        """Audition a browser sample/preset through Live's cue output, or stop. Does not import audio."""
        return compact(**await send("preview_browser", action=action, uri=uri))

    @mcp.tool()
    async def drum_pads(track_index: int, device_path: list[int] | None = None,
                        offset: int = 0, limit: int = 24):
        """Map populated Drum Rack pads to MIDI notes and up to 8 chain indices. Path defaults to [0]."""
        r = await send("get_drum_pads", track_index=track_index, device_path=device_path,
                       offset=offset, limit=limit)
        columns = ("note", "name", "chains", "layers", "mute", "solo", "choke_group")
        return compact(rack=r["name"], path=r["device_path"], count=r["count"],
                       columns=",".join(columns), pads=[[p[k] for k in columns] for p in r["pads"]],
                       next_offset=r.get("next_offset"))

    @mcp.tool()
    async def simpler(track_index: int, device_path: list[int] | None = None,
                      voices: int | None = None, retrigger: bool | None = None,
                      playback_mode: int | None = None, slicing_playback_mode: int | None = None):
        """Read Simpler and sample frames, or set controls. Inspect mode choices first. Path [device,chain,device]."""
        target = {"track_index": track_index, "device_path": [0] if device_path is None else device_path}
        info = await send("get_simpler", **target)
        fields = dict(voices=voices, retrigger=retrigger, playback_mode=playback_mode,
                      slicing_playback_mode=slicing_playback_mode)
        changes = {k: v for k, v in fields.items() if v is not None}
        if changes:
            result = await send("edit_simpler", **target, target_id=info["track_id"],
                                device_id=info["target_id"], **changes)
            return compact(**target, updated={k: result[k] for k in changes})
        state = {k: v for k, v in info.items() if k not in ("track_id", "target_id")}
        if "sample" in info:
            state["sample_loaded"] = info["sample"] is not None
        return compact(**state)
