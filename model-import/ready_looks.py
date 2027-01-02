"""Looks that are already made, each in a folder of Models: NAME.look, NAME.mesh and a textures folder.

They are not converted: their files go to the game as they are. Deleting the folder takes the look out of
the game at the next start, and putting it back brings the look back."""
import json
import os
from pathlib import Path
import re
import struct

HELP = ("This folder is a look that is already made. Delete the folder to take the look out of the game at its next start; "
        "put it back to have the look again. It has no settings: its size and its clothes cannot be changed here.")


def atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    stage = path.with_name(path.name + ".import-next")
    stage.write_bytes(data)
    os.replace(stage, path)


def images_of(mesh):
    """The pictures a mesh uses, by their place in the game's folder."""
    data = mesh.read_bytes()
    if data[:4] != b"glTF":
        raise ValueError(f"{mesh.name} is not a mesh of the game")
    size = struct.unpack_from("<I", data, 12)[0]
    return {"textures/" + Path(image["uri"]).name for image in json.loads(data[20:20 + size]).get("images", []) if "uri" in image}


def read_look(path):
    """What a .look file says, and where its files are: {place in the game: file}."""
    about = json.loads(path.read_text(encoding="utf-8-sig"))
    key, slot, label = about["id"], about["slot"], about["label"]
    if not re.fullmatch(r"u[a-z0-9]{1,6}", key) or re.fullmatch(r"uai\d+", key) or not isinstance(slot, int) or not 200 <= slot <= 231:
        raise ValueError("its id or its slot is not valid")
    if not isinstance(label, str) or not label or re.search(r"[|\x00-\x1f]", label):
        raise ValueError("its label is not valid")
    mesh = path.with_suffix(".mesh")
    files = {f"mobys/moby_{6000 + slot}.glb": mesh} | {rel: path.parent / rel for rel in images_of(mesh)}
    missing = [file.name for file in files.values() if not file.is_file()]
    if missing:
        raise ValueError(f"files are missing: {', '.join(missing)}")
    return {"id": key, "slot": slot, "label": label, "files": files}


def has_looks(workdir):
    return (workdir / "ready-looks.json").is_file() or any((workdir / "Models").rglob("*.look"))


def sync(framework, workdir, archive):
    """Puts in the game the looks whose folder is there, and takes out those whose folder is gone. Returns the failures."""
    ledger = workdir / "ready-looks.json"
    records = json.loads(ledger.read_text(encoding="utf-8")) if ledger.is_file() else {}
    imports = framework / "imports"
    catalogue = imports / "catalogue.txt"
    found, failures = {}, 0
    for path in sorted((workdir / "Models").rglob("*.look")):
        try:
            look = read_look(path)
            if look["id"] in found:
                raise ValueError("this look is in another folder too")
            found[look["id"]] = look
        except (OSError, ValueError, KeyError, TypeError, struct.error) as error:
            failures += 1
            print(f"{path.name}: {error}", flush=True)
    lines = catalogue.read_text(encoding="utf-8").splitlines()
    rows = [line.split("|") for line in lines if line and not line.startswith("#")]
    inside = {row[1]: int(row[2]) for row in rows if row[0] == "look"}

    # A folder that cannot be read is no folder that was deleted: nothing is taken out then.
    gone = {key: slot for key, slot in records.items() if key not in found} if not failures else {}
    there = {key: slot for key, slot in gone.items() if inside.get(key) == slot}
    if there:
        meshes = {f"mobys/moby_{6000 + slot}.glb" for slot in there.values()}
        listed = {row[1] for row in rows if row[0] == "file"}
        kept = [imports / rel for rel in listed if rel.endswith(".glb") and rel not in meshes and (imports / rel).is_file()]
        used = set().union(*(images_of(mesh) for mesh in kept)) if kept else set()
        files = meshes | {rel for mesh in meshes if (imports / mesh).is_file() for rel in images_of(imports / mesh) if rel not in used}
        classes = {str(6000 + slot) for slot in there.values()}
        lines = [line for line in lines if not (
            (row := line.split("|"))[0] == "look" and row[1] in there or row[0] == "class" and row[1] in classes
            or row[0] == "file" and row[1] in files)]
        atomic_write(catalogue, ("\n".join(lines) + "\n").encode("utf-8"))
        for root in [imports, *(framework / "assets").glob("level_*"), *([archive / "imports"] if archive else [])]:
            for rel in files:
                (root / rel).unlink(missing_ok=True)
        print(f"Took out of the game: {', '.join(sorted(there))}, whose folder is no longer in Models.", flush=True)

    rows = [line.split("|") for line in lines if line and not line.startswith("#")]
    for key, look in found.items():
        if inside.get(key) == look["slot"]:
            continue
        taken = ({int(row[2]) for row in rows if row[0] == "look"} | {int(row[1]) - 6000 for row in rows if row[0] == "class"})
        count = sum(row[0] == "look" for row in rows)
        if key in inside or look["slot"] in taken or count >= 48 or count + sum(row[0] == "colour" for row in rows) >= 64:
            failures += 1
            print(f"{look['label']}: its place in the game is taken, or the Cosmetics Station is full.", flush=True)
            continue
        listed = {row[1] for row in rows if row[0] == "file"}
        for rel, file in look["files"].items():
            atomic_write(imports / rel, file.read_bytes())
        added = [f"class|{6000 + look['slot']}|local model", *(f"file|{rel}" for rel in look["files"] if rel not in listed),
                 f"look|{key}|{look['slot']}|-||{look['label']}"]
        lines += added
        rows += [line.split("|") for line in added]
        atomic_write(catalogue, ("\n".join(lines) + "\n").encode("utf-8"))
        print(f"Put in the game: {look['label']}.", flush=True)
        inside[key] = look["slot"]
    after = {key: slot for key, slot in records.items() if key not in gone} | {key: look["slot"] for key, look in found.items()
                                                                            if inside.get(key) == look["slot"]}
    if after != records or not ledger.is_file():
        atomic_write(ledger, (json.dumps(after, indent=2) + "\n").encode("utf-8"))
    return failures


def make_folder(framework, models, key, name):
    """Gives a look of the game its folder in Models."""
    imports = framework / "imports"
    row = next(line.split("|") for line in (imports / "catalogue.txt").read_text(encoding="utf-8").splitlines() if line.startswith(f"look|{key}|"))
    folder, slot = models / name, int(row[2])
    folder.mkdir()
    mesh = imports / f"mobys/moby_{6000 + slot}.glb"
    for rel in images_of(mesh):
        atomic_write(folder / rel, (imports / rel).read_bytes())
    atomic_write(folder / f"{name}.mesh", mesh.read_bytes())
    atomic_write(folder / f"{name}.look", (json.dumps({"_help": HELP, "id": key, "slot": slot, "label": row[5]}, indent=2) + "\n").encode("utf-8"))
    read_look(folder / f"{name}.look")
