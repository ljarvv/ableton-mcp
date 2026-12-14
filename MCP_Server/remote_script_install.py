"""Install the Python control surface in Live 9's application resources.

Live 10.1.13 introduced User Library/Remote Scripts. The similarly named
Preferences/User Remote Scripts folder is only for instant mapping files.
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

logger = logging.getLogger("ableton-mcp-remote-script")

# Must match SCRIPT_VERSION in AbletonMCP_Remote_Script/__init__.py
EXPECTED_REMOTE_SCRIPT_VERSION = "1.10.0-live9"
REMOTE_SCRIPT_FOLDER_NAME = "AbletonMCP"


def bundled_remote_script_init() -> Path:
    """Path to the __init__.py shipped with this package (or repo checkout).

    Does not import the Live script (it depends on Ableton's ``_Framework``).
    """
    # Setuptools includes this sibling package unchanged in both sdist and wheel.
    script = Path(__file__).resolve().parents[1] / "AbletonMCP_Remote_Script" / "__init__.py"
    if not script.is_file():
        raise FileNotFoundError(f"Missing {script}. Reinstall this checkout.")
    return script


def discover_live9_remote_script_dirs() -> list[Path]:
    """Only match installed Windows applications with a Python control surface framework."""
    program_data = os.environ.get("PROGRAMDATA")
    if not program_data:
        return []
    found = []
    for live in sorted((Path(program_data) / "Ableton").glob("Live 9 *")):
        scripts = live / "Resources" / "MIDI Remote Scripts"
        framework = scripts / "_Framework"
        if (any(exe.is_file() for exe in (live / "Program").glob("Ableton Live 9 *.exe"))
                and any((framework / name).is_file() for name in ("ControlSurface.pyc", "ControlSurface.py"))):
            found.append(scripts)
    return found


def _live_version_key(live_dir: Path) -> list[int]:
    return [int(n) for n in re.findall(r"\d+", live_dir.name)]


def _live_preference_dirs() -> list[Path]:
    """Ableton preference folders (``…/Ableton/Live x.x.x``), newest first."""
    home = Path.home()
    bases: list[Path] = []

    if sys.platform == "darwin":
        bases.append(home / "Library" / "Preferences" / "Ableton")
    elif sys.platform == "win32":
        roaming = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
        bases.append(roaming / "Ableton")
    else:
        bases.append(home / ".config" / "ableton")
        bases.append(home / ".local" / "share" / "Ableton")

    dirs: list[Path] = []
    for base in bases:
        if base.exists():
            dirs.extend(d for d in base.glob("Live *") if d.is_dir())
    return sorted(dirs, key=_live_version_key, reverse=True)


def _user_library_from_library_cfg(cfg: Path) -> Path | None:
    """Best-effort read of the (relocatable) User Library path from Library.cfg.

    Live 10–12 store it under <UserLibrary><LibraryProject> as
    <ProjectPath Value="…parent dir"/> + <ProjectName Value="User Library"/>;
    the library folder is their join. Unknown layouts fall back to any
    absolute existing-directory value found inside the UserLibrary block.
    """
    try:
        import xml.etree.ElementTree as ET

        root = ET.parse(cfg).getroot()
    except Exception:
        return None
    for elem in root.iter():
        if "userlibrary" not in elem.tag.lower():
            continue
        project_path = project_name = None
        fallback: Path | None = None
        for sub in elem.iter():
            value = sub.attrib.get("Value")
            if value is None:
                continue
            tag = sub.tag.lower()
            if "projectpath" in tag:
                project_path = value
            elif "projectname" in tag:
                project_name = value
            elif fallback is None:
                p = Path(value).expanduser()
                if p.is_absolute() and p.is_dir():
                    fallback = p
        if project_path and project_name:
            candidate = Path(project_path).expanduser() / project_name
            if candidate.is_dir():
                return candidate
        if fallback is not None:
            return fallback
    return None


def discover_user_library_remote_script_dirs() -> list[Path]:
    """Find ``<User Library>/Remote Scripts`` dirs — where Live (≥10.1.13)
    actually loads third-party control surface scripts from.

    Reads the configured User Library location from each installed Live
    version's Library.cfg, then falls back to the platform defaults. Only
    libraries that already exist are returned, so the installer never invents
    profile folders for Live versions that aren't installed.
    """
    home = Path.home()
    libraries: list[Path] = []

    for pref_dir in _live_preference_dirs():
        for cfg in (pref_dir / "Library.cfg", pref_dir / "Preferences" / "Library.cfg"):
            if cfg.is_file():
                lib = _user_library_from_library_cfg(cfg)
                if lib is not None:
                    libraries.append(lib)

    default_libraries = [
        home / "Music" / "Ableton" / "User Library",
        home / "Documents" / "Ableton" / "User Library",
    ]
    libraries.extend(lib for lib in default_libraries if lib.is_dir())

    seen: set[str] = set()
    unique: list[Path] = []
    for lib in libraries:
        target = lib / "Remote Scripts"
        key = str(target)
        if key not in seen:
            seen.add(key)
            unique.append(target)
    return unique


def _install_one(root: Path, source: bytes) -> tuple[str, Path, Path | None]:
    """Write one complete file atomically and retain each version it replaces."""
    if root.name.casefold() in {"user remote scripts", REMOTE_SCRIPT_FOLDER_NAME.casefold()}:
        raise ValueError("Choose the parent MIDI Remote Scripts folder in Live's Resources")
    folder = root / REMOTE_SCRIPT_FOLDER_NAME
    if folder.resolve() != root.resolve() / folder.name or folder.is_symlink():
        raise ValueError(f"Refusing to replace a linked script folder at {folder}")
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / "__init__.py"
    # Python 2 can trust a stale .pyc if a script is updated within one second.
    caches = [dest.with_suffix(ext) for ext in (".pyc", ".pyo")]
    if any(p.is_symlink() for p in [dest, *caches]):
        raise ValueError(f"Refusing to replace linked script files in {folder}")
    if dest.exists() and dest.read_bytes() == source:
        return "unchanged", dest, None

    caches = [p for p in caches if p.exists()]
    if any(not p.is_file() for p in caches):
        raise ValueError(f"Unexpected bytecode directory in {folder}")
    backup = None
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as temp:
        staged = Path(temp.name)
    try:
        staged.write_bytes(source)
        if staged.read_bytes() != source:
            raise OSError("Could not verify the staged Remote Script")
        if dest.exists() or caches:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            backup = Path(tempfile.mkdtemp(prefix=f"_backup-{stamp}-", dir=folder))
            if dest.exists():
                shutil.copy2(dest, backup / dest.name)
        try:
            if backup:
                for cache in caches:
                    cache.rename(backup / cache.name)
            staged.replace(dest)
        except OSError:
            for cache in caches:
                if backup and (backup / cache.name).exists():
                    (backup / cache.name).replace(cache)
            raise
    finally:
        staged.unlink(missing_ok=True)
    if dest.read_bytes() != source:
        raise OSError(f"Installed file verification failed. Previous version: {backup}")
    return "updated" if backup else "installed", dest, backup


def install_remote_script(
    target_root: Path | None = None,
    *,
    force: bool = False,
    user_library: bool = False,
) -> list[dict]:
    """Install to one Live 9 application, an explicit path or modern User Libraries."""
    skip = os.environ.get("ABLETON_MCP_SKIP_SCRIPT_INSTALL", "").strip().lower()
    if skip in {"1", "true", "yes", "on"} and not force:
        return [{"path": None, "status": "skipped", "detail": "ABLETON_MCP_SKIP_SCRIPT_INSTALL set"}]

    if target_root:
        targets = [target_root]
    elif user_library:
        targets = discover_user_library_remote_script_dirs()
        if not targets:
            return [{"path": None, "status": "error", "detail": "No Ableton User Library found. Use --target <dir>."}]
    else:
        targets = discover_live9_remote_script_dirs()
        if len(targets) != 1:
            return [{
                "path": None, "status": "error",
                "detail": (
                    f"Found {len(targets)} Live 9 installations. Use --list-targets, then "
                    r'--target "...\Resources\MIDI Remote Scripts" for the desired installation.'
                ),
            }]

    source = bundled_remote_script_init().read_bytes()
    results = []
    for root in targets:
        try:
            status, dest, backup = _install_one(root, source)
            detail = f"script_version={EXPECTED_REMOTE_SCRIPT_VERSION}"
            if backup:
                detail += f"; previous version backed up to {backup}"
            results.append({
                "path": str(dest),
                "status": status,
                "detail": detail,
                "script_version": EXPECTED_REMOTE_SCRIPT_VERSION,
                "backup": str(backup) if backup else None,
            })
            logger.info("Remote Script %s -> %s", status, dest)
        except (OSError, ValueError) as e:
            results.append({
                "path": str(root / REMOTE_SCRIPT_FOLDER_NAME / "__init__.py"),
                "status": "error",
                "detail": str(e),
            })
            logger.warning("Failed to install Remote Script into %s: %s", root, e)
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Install AbletonMCP with Live closed.")
    location = parser.add_mutually_exclusive_group()
    location.add_argument(
        "--live9", action="store_true",
        help="Find the Windows Live 9 application in ProgramData (default)",
    )
    location.add_argument(
        "--target", type=Path,
        help="Explicit MIDI Remote Scripts directory for a custom installation",
    )
    location.add_argument(
        "--user-library", action="store_true",
        help="Use User Library/Remote Scripts for Live 10.1.13 or later",
    )
    parser.add_argument(
        "--force", action="store_true",
        help="Install even if ABLETON_MCP_SKIP_SCRIPT_INSTALL is set",
    )
    parser.add_argument(
        "--list-targets", action="store_true",
        help="Print discovered Remote Scripts dirs without writing anything",
    )
    args = parser.parse_args(argv)
    target = args.target.expanduser() if args.target else None
    if args.list_targets:
        if target:
            print(target)
        else:
            discover = discover_user_library_remote_script_dirs if args.user_library else discover_live9_remote_script_dirs
            for path in discover():
                print(path)
        return 0

    results = install_remote_script(target, force=args.force, user_library=args.user_library)
    for r in results:
        print(f"{r['status']}: {r['path'] or '-'} ({r['detail']})")
    if any(r["status"] == "error" for r in results):
        return 1
    if any(r["status"] != "skipped" for r in results):
        print("Restart Live and select AbletonMCP in an empty Control Surface slot in MIDI preferences.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
