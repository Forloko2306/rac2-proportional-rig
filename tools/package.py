"""Writes, in "dist", the mod's .zip and SHA256SUMS."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SOURCES = {".cpp", ".hpp", ".h", ".dll", ".lib", ".pdb", ".pyc"}
# What the repository needs and the players do not.
NOT_PACKED = {"build", "dist", "tools", "src", "__pycache__", ".git", ".github", ".sdk"}
BUILD_ONLY = {"generate.py", "gen_weapon_menu.py", "generate-rig-header.py", "build.ps1", "PUBLISHING.md", ".gitignore", ".gitattributes"}


def from_the_games():
    """The files Prepare Game Files makes: they never go in a package."""
    listing = ROOT / "game-files.json"
    names = {item["name"] for item in json.loads(listing.read_text(encoding="utf-8"))["files"]} if listing.is_file() else set()
    return {ROOT / name for name in names} | set((ROOT / "held-models").rglob("*"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    manifest = json.loads((ROOT / "openrac-mod.json").read_text(encoding="utf-8"))
    library = manifest["plugin"]["windows-x86_64"]
    built = ROOT / "build" / library
    if not built.is_file():
        sys.exit(f"{library} is not built: run build.ps1 first.")
    if manifest["version"].encode() not in built.read_bytes():
        sys.exit(f"The DLL is not version {manifest['version']}.")
    private = from_the_games()
    files = {library: built.read_bytes()}
    for path in ROOT.rglob("*"):
        parts = path.relative_to(ROOT).parts
        if (path.is_file() and path not in private and path.suffix not in SOURCES and path.name not in BUILD_ONLY
                and parts[0] not in NOT_PACKED and "__pycache__" not in parts):
            files["/".join(parts)] = path.read_bytes()
    args.dist.mkdir(parents=True, exist_ok=True)
    for old in args.dist.glob(f"{manifest['id']}-*.zip"):
        old.unlink()
    target = args.dist / f"{manifest['id']}-{manifest['version']}-windows-x86_64.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as out:
        for name in sorted(files, key=lambda name: (name != "openrac-mod.json", name)):
            entry = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            out.writestr(entry, files[name])
    (args.dist / "SHA256SUMS").write_text(f"{sha256(target.read_bytes()).hexdigest()}  {target.name}\n", encoding="utf-8", newline="\n")
    print(f"{target.name}: {len(files)} files, {target.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
