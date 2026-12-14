"""Small, bounded sound searches and guarded multi-device edits for Live 9."""
import math
import re
import time
from collections import OrderedDict
from typing import Any

from mcp.server.fastmcp.exceptions import ToolError
from pydantic import StrictBool, StrictInt

from .previews import PreviewCache, check_stopped


def _require(ok, message):
    if not ok:
        raise ToolError(message)


def _number(value):
    return type(value) in (int, float) and abs(value) <= 1e15 and math.isfinite(value)


def _path(path):
    parts = path.strip("/").split("/")
    _require(1 <= len(parts) <= 13 and all(parts) and len(path) <= 4096, "Use an exact Live browser path")
    root = "_".join(parts[0].casefold().split())
    parts[0] = "plugins" if root in ("plug-ins", "plug_ins") else root
    return "/".join(parts)


# Hints stay in the MCP process. Never store Live handles, parameter values or MIDI here.
_TTL = 180
_labels = OrderedDict()


def observe_parameters(page, *, offset=0, query=None):
    """Collect index/name hints across reads. A changed index invalidates the device."""
    key, count = page["device_id"], page["count"]
    if count > 512:
        _labels.pop(key, None)
        return
    now = time.monotonic()
    fresh = {p["index"]: p["name"] for p in page["parameters"]}
    first, old_count, known = _labels.pop(key, (now, count, {}))
    if (now - first >= _TTL or count != old_count or
            any(i in known and known[i] != name for i, name in fresh.items())):
        first, known = now, {}
    known.update(fresh)
    _labels[key] = (first, count, known)
    if len(_labels) > 64:
        _labels.popitem(last=False)


def _words(text):
    return re.findall(r"[^\W_]+", text.casefold())


def _folder_for(query):
    words = set(_words(query))
    for tags, path in (
        ("drum drums kit kick snare", "drums"),
        ("organ tine keys piano clav", "sounds/Piano & Keys"),
        ("guitar nylon strat plucked", "sounds/Guitar & Plucked"),
        ("lead glide", "sounds/Synth Lead"),
        ("pad pads", "sounds/Pad"),
        ("bass", "sounds/Bass"),
        ("delay echo chorus reverb phaser flanger compressor eq saturator amp cabinet", "audio_effects"),
    ):
        if words.intersection(tags.split()):
            return path
    return "instruments"


class _Library:
    """Index one requested folder at a time. Discard the oldest of 16 folders."""
    def __init__(self):
        self.folders = OrderedDict()

    async def search(self, send, query, path, kind, limit, refresh):
        terms = _words(query)
        _require(terms and len(query) <= 128 and 1 <= limit <= 16, "Use 1–128 search characters and limit 1–16")
        _require(kind in (None, "preset", "device", "sample"), "Use preset, device or sample")
        path = _path(path or ("samples" if kind == "sample" else _folder_for(query)))
        scope = (await send("get_target_identity", track_type="master", track_index=0))["target_id"]
        key = (scope, path)
        entry = self.folders.get(key)
        cached = bool(entry and not refresh and time.monotonic() - entry[0] < _TTL)
        if cached:
            _, rows, partial, searches = entry
            self.folders.move_to_end(key)
        else:
            rows, offset, partial = [], 0, False
            for _ in range(3):
                page = await send("get_browser_items_at_path", path=path, offset=offset, limit=100)
                rows.extend((path + "/" + item["name"], item["kind"]) for item in page["items"])
                offset = page.get("next_offset")
                partial = bool(page.get("truncated") or offset is not None)
                if offset is None:
                    break
            searches = {}
            self.folders[key] = time.monotonic(), rows, partial, searches
            self.folders.move_to_end(key)
            if len(self.folders) > 16:
                self.folders.popitem(last=False)

        def ranked(candidates):
            matches = []
            for address, item_kind in candidates:
                if item_kind not in ("preset", "sample", "device") or (kind and item_kind != kind):
                    continue
                name = address.rsplit("/", 1)[-1].casefold()
                words = _words(name)
                score = sum(term in name for term in terms)
                if score:
                    hits = sum(term in address.casefold() for term in terms)
                    matches.append((-hits, -score, -sum(term in words for term in terms), address, item_kind))
            return sorted(matches)

        found = ranked(rows)
        # Recursive search is only needed on a miss. Respect Live's own traversal limits.
        if ((not found or -found[0][0] < len(terms))
                and (partial or any(k in ("folder", "device") for _, k in rows))):
            search = (query.casefold(), kind, limit)
            if search not in searches:
                page = await send("search_browser", category=path, query=query, kind=kind,
                                  max_results=limit, max_nodes=600, max_ms=1500)
                if len(searches) >= 8:
                    del searches[next(iter(searches))]
                searches[search] = ([(r["path"], r["kind"]) for r in page["results"]],
                                    page["truncated"] or page["visited"] == 1)
                cached = False
            nested, truncated = searches[search]
            found = ranked(set(rows).union(nested))
            partial = partial or truncated
        return dict(folder=path, columns="path,kind", matches=[[row[3], row[4]] for row in found[:limit]],
                    cached=cached, truncated=partial or len(found) > limit or None,
                    approximate=any(-row[0] < len(terms) for row in found[:limit]) or None)


def _validate(patches, mix):
    _require(len(patches) <= 8, "Patch at most 8 devices at once")
    seen = set()
    for request in patches:
        _require(len(request) == 2, "Supply [device index or path, rows]")
        device, rows = request
        path = [device] if type(device) is int else device
        _require(isinstance(path, list) and 1 <= len(path) <= 9 and len(path) % 2 and
                 all(type(i) is int and i >= 0 for i in path), "Invalid device path")
        _require(tuple(path) not in seen, "Group all changes to one device in one patch")
        seen.add(tuple(path))
        _require(isinstance(rows, list) and 1 <= len(rows) <= 32, "Use 1–32 changes per device")
        for r in rows:
            _require(isinstance(r, list) and len(r) in (2, 3) and isinstance(r[-2], str) and
                     1 <= len(r[-2]) <= 256 and _number(r[-1]) and
                     (len(r) == 2 or type(r[0]) is int and r[0] >= 0),
                     "Use [exact name,value] or [index,exact name,value] with finite raw values")
    _require(not set(mix) - {"volume", "mute", "panning", "sends"}, "Use volume, panning, mute or sends")
    for k, lo in (("volume", 0), ("panning", -1)):
        if k in mix:
            _require(_number(mix[k]) and lo <= mix[k] <= 1, f"Use {k} between {lo} and 1")
    _require(type(mix.get("mute", False)) is bool, "Use true or false for mute")
    sends = mix.get("sends", {})
    _require(isinstance(sends, dict) and ("sends" not in mix or 1 <= len(sends) <= 64) and
             all(re.fullmatch(r"0|[1-9][0-9]?", k) and _number(v) and 0 <= v <= 1 for k, v in sends.items()),
             "Use 1–64 sends keyed by decimal index with levels 0–1")


async def _controls(send, target, path, requests, device_id=None):
    """Resolve unambiguous exact names. Always re-read values, IDs, labels and automation."""
    current = {}
    names = [r[0] for r in requests if len(r) == 2]
    hint = _labels.get(device_id)
    count = None

    async def page(offset, limit, query=None):
        nonlocal device_id, count
        r = await send("get_parameter_page", **target, device_path=path, offset=offset, limit=limit, query=query)
        _require(r["track_id"] == target["target_id"] and device_id in (None, r["device_id"])
                 and count in (None, r["count"]),
                 "Device changed. Preview again.")
        device_id, count = r["device_id"], r["count"]
        observe_parameters(r)
        current.update({p["index"]: p for p in r["parameters"]})
        return r.get("next_offset")

    if names:
        # Live scans twice as many indices per filtered page. Known sparse queries
        # can skip transferring unrelated knobs, but still check for new duplicates.
        query = None
        if hint and time.monotonic() - hint[0] < _TTL and len(names) == 1 and len(names[0]) <= 128:
            if hint[1] > 64 and names[0] in hint[2].values():
                query = names[0]
        offset = 0
        while offset is not None:
            following = await page(offset, 64, query)
            _require(count <= 512, "Use explicit [index,exact name,value] for devices above 512 controls")
            _require(following is None or offset < following < count, "Incomplete parameter page")
            offset = following
    changes = {}
    for row in requests:
        name, value = row[-2:]
        if len(row) == 2:
            indices = [i for i, p in current.items() if p["name"] == name]
            _require(len(indices) == 1, f"Unknown or ambiguous control {name!r}. Use get_device_parameters and an explicit index.")
            index = indices[0]
        else:
            index = row[0]
        _require(index not in changes, "Duplicate parameter index")
        changes[index] = [index, name, value]
    missing = sorted(changes.keys() - current.keys())
    for i in missing:
        if i not in current:
            await page(i, min(64, missing[-1] - i + 1))
    before = []
    for i, name, value in changes.values():
        p = current.get(i)
        _require(p and p["name"] == name, f"Control {i} changed. Read get_device_parameters again.")
        _require(p["enabled"] and not p.get("automation"), f"{name} disabled or automated")
        _require(p["min"] <= value <= p["max"] and (not p["quantized"] or value == int(value)),
                 f"{name} requires {p['min']} to {p['max']}" + (" in whole numbers" if p["quantized"] else ""))
        before.append(p["value"])
    return dict(device_path=path, device_id=device_id, changes=list(changes.values())), before


async def _mixer_values(send, target, mix, guarded):
    with_ids = guarded and bool(mix.get("sends"))
    before = await send("get_mixer_state", **target, with_return_ids=with_ids or None)
    result, returns = {}, {}
    for key in mix:
        if key == "sends":
            _require(all(int(k) < len(before[key]) for k in mix[key]), "Available sends changed")
            result[key] = {k: before[key][int(k)]["value"] for k in mix[key]}
            if with_ids:
                returns = {k: before[key][int(k)].get("return_id") for k in mix[key]}
                _require(all(returns.values()), "Missing return identity. Check the return tracks.")
        elif key == "mute":
            result[key] = before[key]
        else:
            result[key] = before[key]["value"]
    return result, returns


async def _prepare(send, args, create, session):
    """Preflight all browser entries and existing controls before writing anything."""
    effects, patches, mix = args["effects"] or [], args["patches"] or [], args["mix"] or {}
    _require(len(effects) <= 6, "Use up to six audio effects")
    _validate(patches, mix)
    if create:
        name = args["name"]
        _require(name and name.strip() and len(name) <= 256 and args["instrument"], "Supply name and instrument path")
    else:
        _require(args["track_index"] is not None and args["track_index"] >= 0, "Supply track_index")
        _require(effects or patches or mix, "Supply effects, patches or mix")
    # live9 validates the current host's control guards before exposing an editable Set.
    set_id = (await send("get_script_info")).get("set_id")
    _require(all(int(k) < session["return_track_count"] for k in mix.get("sends", {})), "Send index unavailable")
    index = session["track_count"] if create else args["track_index"]
    target = dict(track_index=index)
    chain = []
    if not create:
        track = await send("get_track_info", **target, offset=0, limit=1, include_device_ids=True)
        target["target_id"] = track["target_id"]
        name = track["name"]
        chain = [[d["name"], d.get("target_id")] for d in track["devices"]]
        _require(not set_id or all(t for _, t in chain), "Missing device identities. Update the Remote Script.")
    paths = ([_path(args["instrument"])] if create else []) + [_path(p) for p in effects]
    _require(len(chain) + len(paths) <= 128, "Device chain would exceed 128 devices")
    items = []
    for n, path in enumerate(paths):
        root, _, leaf = path.partition("/")
        allowed = ("instruments", "sounds", "drums", "plugins", "packs", "user_library", "user_folders")
        if create and not n:
            _require(root in allowed and leaf, "Use an instrument or kit path from find_sound")
        else:
            _require(root == "audio_effects" and leaf, "Use audio_effects/ paths to avoid replacing an instrument")
        result = await send("get_browser_item", path=path)
        item = result.get("item", {})
        _require(item.get("is_loadable") and item.get("kind") in ("preset", "device"),
                 f"Not a loadable device or preset: {path}")
        items.append([path, item["uri"]])
    ready, pending = [], []
    for device, rows in patches:
        path = [device] if type(device) is int else device
        _require(path[0] < len(chain) + len(items), "Patch index outside planned chain")
        if path[0] < len(chain):
            current_id = chain[path[0]][1] if len(path) == 1 else None
            ready.append(await _controls(send, target, path, rows, current_id))
        else:
            _require(len(path) == 1, "Use design_sound on nested controls after loading the rack")
            pending.append([path, rows])
    mixer, returns = {}, {}
    if mix and not create:
        mixer, returns = await _mixer_values(send, target, mix, guarded=bool(set_id))
    elif mix and set_id:
        # The track has no mixer yet. Bind each requested send to the real return now.
        for k in mix.get("sends", {}):
            bus = await send("get_target_identity", track_type="return", track_index=int(k), set_id=set_id)
            returns[k] = bus["target_id"]
    return dict(set_id=set_id, target=target, name=name, chain=chain, items=items, ready=ready,
                pending=pending, mixer=mixer, returns=returns)


async def _apply(send, compact, plan, mix, create):
    target = dict(plan["target"], set_id=plan["set_id"], require_stopped=True)
    index = target["track_index"]
    loaded = []
    chain = [r[1] for r in plan["chain"]]
    mixer = plan["mixer"]
    patched, created, mixed = 0, False, False
    step = "track creation"
    try:
        if create:
            r = await send("edit_structure", set_id=plan["set_id"], require_stopped=True,
                           action="create_track", kind="midi", name=plan["name"], expected_track_count=index)
            created = True
            _require(r["track_index"] == index and r["name"] == plan["name"], "Created track changed")
            target["target_id"] = r["target_id"]
            if mix:
                step = "checking new mixer"
                mixer, returns = await _mixer_values(send, target, mix, guarded=True)
                _require(returns == plan["returns"], "Return tracks changed during creation")
        for path, uri in plan["items"]:
            step = "load " + path
            position = len(chain)
            r = await send("load_browser_item", **target, item_uri=path, expected_uri=uri,
                           expected_device_count=position, expected_device_ids=chain.copy())
            _require(r["track_index"] == index and r["target_id"] == target["target_id"]
                     and r["device_indices"] == [position] and len(r["device_ids"]) == 1,
                     "Unexpected device placement. Inspect the device chain.")
            chain.append(r["device_ids"][0])
            loaded.append([position, r["new_devices"][0]])
        step = "checking loaded devices"
        if loaded:
            track = await send("get_track_info", **target, offset=0, limit=1, include_device_ids=True)
            _require(track["target_id"] == target["target_id"] and
                     [d["target_id"] for d in track["devices"]] == chain, "Device chain changed during loading")
            if create:
                _require(track["devices"][0]["type"] not in ("audio_effect", "midi_effect"),
                         "Live loaded an effect where the instrument was expected")
        ready = list(plan["ready"])
        for path, rows in plan["pending"]:
            ready.append(await _controls(send, target, path, rows, chain[path[0]]))
        # Recheck the exact snapshot inside the same Live callback as the setter.
        for patch, values in ready:
            step = "patch " + str(patch["device_path"])
            r = await send("set_device_patch", **target, **patch, expected_values=values)
            _require(r["verified"] == len(patch["changes"]), "Patch readback incomplete")
            patched += r["verified"]
        if mix:
            step = "mix"
            r = await send("set_track_mixer", **target, **mix, expected_mixer=mixer,
                           expected_return_ids=plan["returns"] or None)
            _require(r["target_id"] == target["target_id"], "Mixer target changed")
            mixed = True
        return compact(track_index=index, name=plan["name"], loaded=loaded or None,
                       verified_controls=patched or None, mixed=mixed or None)
    except Exception as exc:
        raise ToolError(compact(message=f"{exc}. Inspect the track before retrying. Partial changes are possible.",
                                step=step, track_index=index, created=created, loaded=loaded,
                                verified_controls=patched, mixed=mixed)) from exc


def register(mcp, send, compact):
    previews, library = PreviewCache(), _Library()

    @mcp.tool()
    async def find_sound(query: str, path: str = "", kind: str | None = None, limit: StrictInt = 6,
                         refresh: StrictBool = False):
        """Rank name matches in a Live folder. Blank path guesses category. Cache 3 min. Kind device, preset or sample."""
        return compact(**await library.search(send, query, path, kind, limit, refresh))

    async def configure(kind, commit, **args):
        create = kind == "create_instrument_track"
        session = await check_stopped(send) if commit is not None else await send("get_session_info")
        args, expected = previews.take(kind, commit, args)
        plan = await _prepare(send, args, create, session)
        if expected is None:
            return compact(track_index=plan["target"]["track_index"], name=plan["name"],
                           load=[p for p, _ in plan["items"]] or None,
                           controls=sum(len(rows) for _, rows in args["patches"] or []) or None,
                           mix=args["mix"], check_after_load=[p for p, _ in plan["pending"]] or None,
                           commit=previews.issue(kind, args, plan) if plan["set_id"] else None,
                           warning="Preview only. Reload Remote Script 1.11.0 for edits." if not plan["set_id"]
                           else "Stop playback before committing." if session["is_playing"] else None)
        previews.check(expected, plan)
        return await _apply(send, compact, plan, args["mix"], create)

    @mcp.tool()
    async def create_instrument_track(name: str | None = None, instrument: str | None = None,
                                      effects: list[str] | None = None, patches: list[list[Any]] | None = None,
                                      mix: dict[str, Any] | None = None, commit: str | None = None):
        """Preview new MIDI track with instrument and audio_effects/ paths. Patch and mix as design_sound. Then send only commit."""
        return await configure("create_instrument_track", commit, name=name, instrument=instrument, effects=effects,
                               patches=patches, mix=mix)

    @mcp.tool()
    async def design_sound(track_index: StrictInt | None = None, patches: list[list[Any]] | None = None,
                           effects: list[str] | None = None, mix: dict[str, Any] | None = None, commit: str | None = None):
        """Preview audio_effects/ appends, patches [[device index or path,[[exact name,raw value],...]]] and mix (volume, panning, mute, sends). Optional index before name. Then send only commit."""
        return await configure("design_sound", commit, track_index=track_index, effects=effects, patches=patches, mix=mix)
