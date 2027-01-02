"""Import new character models into an existing Going Commando catalogue."""

import argparse
from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import unicodedata

sys.path.insert(0, str(Path(__file__).resolve().parent))  # not there when Python runs isolated
from model_pictures import PICTURES, WITHOUT_PICTURES, give_pictures
import ready_looks


FORMATS = {".blend", ".fbx", ".glb", ".gltf", ".obj"}
SUPPORT = {".bin", ".dds", ".exr", ".jpeg", ".jpg", ".json", ".mtl", ".png", ".tga", ".tif", ".tiff", ".webp"}
SLOTS = range(232, 256)
EXPORT_REVISION = 10
BLENDER_EXPORT_REVISION = 10


# Parts that stay out of the game, whatever the settings say.
PRIVATE = re.compile(r"genital|futa|penis|vagin|vulva|testic|nipple|anus|dildo|\bdick|\bcock\b|pussy|clitor|\bmy_?ass\b", re.I)
# What a character wears, by the names of the pieces: both halves at once, the top, the bottom, and what goes under.
WHOLE = re.compile(r"dress|(?:body|swim|jump|cat)?suit(?!case)|leotard|robe\b|overall|kimono|romper|combinaison|\btenue compl", re.I)
UPPER = re.compile(r"\b(?:top|tops|tank)\b|shirt|blouse|hoodie|sweater|corset|tunic|\bhaut\b|chemis|chandail|d[eé]bardeur", re.I)
OUTER = re.compile(r"jacket|coat\b|cardigan|vest\b|veste\b|manteau|blouson|gilet|\bcape\b", re.I)
LOWER = re.compile(r"shorts|pants(?!u)|trouser|jeans|skirt|legging|tights|pantalon|\bjupe|collants?\b", re.I)
UNDER = re.compile(r"\bbra\b|bikini|panties|panty|thong|underwear|lingerie|briefs|soutien|culotte|\bslip\b", re.I)
DETAIL = re.compile(r"^acc\b|button|zip|belt|bouton|ceinture|sangle|shadow|outline|\bold\b", re.I)


def atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    stage = path.with_name(path.name + ".import-next")
    stage.write_bytes(data)
    os.replace(stage, path)


def save_json(path, data):
    atomic_write(path, (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))


def atomic_link(source, target):
    stage = target.with_name(target.name + ".import-link")
    if stage.is_file():
        stage.unlink()
    try:
        os.link(source, stage)
    except OSError:
        shutil.copy2(source, stage)
    os.replace(stage, target)


def rows_of(catalogue):
    return [line.split("|") for line in catalogue.splitlines() if line and not line.startswith("#")]


@contextmanager
def import_lock(path):
    import msvcrt

    with path.open("a+b") as handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            yield False
        else:
            try:
                yield True
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def blender_path():
    configured = os.environ.get("OPENRAC_BLENDER") or shutil.which("blender")
    if configured:
        return Path(configured)
    roots = [Path(os.environ.get(name, r"C:\Program Files")) / "Blender Foundation"
             for name in ("ProgramFiles", "ProgramW6432")]
    candidates = {p for root in roots for p in root.glob("Blender */blender.exe") if p.is_file()}
    if not candidates:
        raise FileNotFoundError("Blender not found. Install Blender or set OPENRAC_BLENDER to its executable.")
    return max(candidates, key=lambda p: tuple(map(int, re.findall(r"\d+", p.parent.name))))


def fingerprint(source, dependencies, reference):
    revision = BLENDER_EXPORT_REVISION if source.suffix.lower() == ".blend" else EXPORT_REVISION
    digest = sha256(str(revision).encode())
    digest.update(sha256(reference).digest())
    # File metadata avoids rereading gigabytes of source data at each game launch.
    for file in (source, *dependencies):
        stat = file.stat()
        digest.update(f"{file.name}\0{stat.st_size}\0{stat.st_mtime_ns}\n".encode())
    return digest.hexdigest()


def look_label(source, inbox, outfit=None):
    title = source.stem if source.parent == inbox else f"{source.parent.name} - {source.stem}"
    if outfit:
        # The folder names the character better than the file (two Angela.blend files, for example).
        title = f"{source.parent.name if source.parent != inbox else source.stem} - {outfit}"
    label = unicodedata.normalize("NFKD", title).encode("ascii", errors="ignore").decode()
    return re.sub(r"[|\x00-\x1f\x7f]", " ", label).strip()[:40] or "Imported Character"


def choose_slot(rows, records):
    looks = [row for row in rows if row[0] == "look"]
    if len(looks) >= 48 or len(looks) + sum(row[0] == "colour" for row in rows) >= 64:
        raise ValueError("The Cosmetics Station catalogue is full. The existing looks were kept.")
    occupied = ({int(row[1]) - 6000 for row in rows if row[0] == "class"}
                | {int(row[2]) for row in looks} | {item["slot"] for item in records.values()})
    slot = next((slot for slot in SLOTS if slot not in occupied), None)
    if slot is None:
        raise ValueError("There are no free automatic look IDs.")
    return slot


def import_files(output, reference, slot):
    from msf_parts import Glb

    rel = f"mobys/moby_{6000 + slot}.glb"
    model = Glb.read(output / rel)
    if len(model.doc["skins"][0]["joints"]) != 111 or model.skeleton_parents() != reference.skeleton_parents():
        raise ValueError("The export has an incompatible animation skeleton.")
    uniform = model.doc.get("extras", {}).get("originalProportions")
    pivots = uniform.get("pivotOffset") if uniform else None
    ref_joints = [dict(reference.doc["nodes"][i]) for i in reference.doc["skins"][0]["joints"]]
    nodes = [dict(model.doc["nodes"][i]) for i in model.doc["skins"][0]["joints"]]
    if pivots is not None:
        if pivots != len(model.bin) - struct.calcsize("<4s333f") or model.bin[pivots:pivots + 4] != b"ORP1":
            raise ValueError("The export has invalid imported pivots")
        matrices = model.accessor(model.doc["skins"][0]["inverseBindMatrices"])[0]
        places = [struct.unpack_from("<3f", model.bin, pivots + 4 + 12 * j) for j in range(111)]
        parents = model.skeleton_parents()

        def turned(matrix, point):
            """A place or a way in the frame of a joint: the upper eyelids' joints are turned at rest."""
            return [sum(matrix[4 * axis + k] * point[axis] for axis in range(3)) for k in range(3)]

        for j, (node, ref_node, matrix) in enumerate(zip(nodes, ref_joints, matrices)):
            point, parent = places[j], parents[j]
            if not all(math.isfinite(v) and abs(v) < 128 for v in point):
                raise ValueError("The export contains a pivot outside model space")
            local = point if parent < 0 else turned(matrices[parent], [p - q for p, q in zip(point, places[parent])])
            if (any(not math.isclose(p, -m, abs_tol=1e-4) for p, m in zip(turned(matrix, point), matrix[12:15]))
                    or any(not math.isclose(p, q, abs_tol=1e-4) for p, q in zip(local, node.get("translation", (0, 0, 0))))):
                raise ValueError("The export has inconsistent bind matrices")
            node.pop("translation", None)
            ref_node.pop("translation", None)
    if nodes != ref_joints:
        raise ValueError("The export has a different bind pose.")
    expected = [p[2] for part in reference.prims() for p in part["attrs"]["POSITION"][0]]
    points = []
    for part in model.prims():
        attrs = part["attrs"]
        points.extend(p[2] for p in attrs["POSITION"][0])
        for joints, weights in zip(attrs["JOINTS_0"][0], attrs["WEIGHTS_0"][0]):
            if max(joints) >= 111 or not math.isclose(sum(weights), 1., abs_tol=1e-5):
                raise ValueError("The export contains invalid skin weights.")
    floor = min(expected)
    height = uniform["uniformScale"] * uniform["sourceHeight"] if uniform else max(expected) - floor
    if (not math.isfinite(height) or height <= 0 or not math.isclose(min(points), floor, abs_tol=1e-5)
        or not math.isclose(max(points) - min(points), height, abs_tol=1e-5)):
        raise ValueError("The fitted model's height or ground plane is inconsistent.")
    files = {}
    for image in model.doc.get("images", []):
        name = image["uri"].removeprefix("../textures/")
        if image["uri"] == name or not re.fullmatch(rf"a{slot}_[0-9a-f]{{8}}_\d{{3}}\.png", name):
            raise ValueError(f"Unexpected exported texture: {image['uri']}")
        files["textures/" + name] = (output / "textures" / name).read_bytes()
    files[rel] = (output / rel).read_bytes()
    return files


def publish(framework, backups, before, variants):
    imports = framework / "imports"
    catalogue = imports / "catalogue.txt"
    rows = rows_of(before)
    by_slot = {int(row[2]): row for row in rows if row[0] == "look"}
    occupied = {row[1] for row in rows if row[0] == "class"}
    new = 0
    for slot, _, _ in variants:
        existing = by_slot.get(slot)
        if existing and existing[1] != f"uai{slot}":
            raise ValueError(f"Look {slot} is already used by another model.")
        if not existing:
            if str(6000 + slot) in occupied:
                raise ValueError(f"Model class {6000 + slot} is already in use.")
            new += 1
    if sum(row[0] == "look" for row in rows) + new > 48 or sum(row[0] in {"look", "colour"} for row in rows) + new > 64:
        raise ValueError("The Cosmetics Station catalogue is full.")

    if catalogue.read_text(encoding="utf-8") != before:
        raise RuntimeError("The catalogue changed during conversion. Retry the import.")
    backup = backups / (datetime.now().strftime("%Y%m%d-%H%M%S-%f") + f"-look-{variants[0][0]}")
    atomic_write(backup / "catalogue.txt", catalogue.read_bytes())
    changed = []
    try:
        additions = []
        removed_prefixes = []
        removed_models = set()
        for slot, label, files in variants:
            # MSF stores IDs in seven characters and treats names beginning with 'u' as imports.
            key, model_class = f"uai{slot}", str(6000 + slot)
            model_path = f"mobys/moby_{model_class}.glb"
            removed_prefixes.extend((f"look|{key}|", f"class|{model_class}|", f"file|textures/a{slot}_"))
            removed_models.add(f"file|{model_path}")
            additions.extend((f"class|{model_class}|local model", *(f"file|{rel}" for rel in files),
                              f"look|{key}|{slot}|-||{label}"))
            # New imports have new texture names, so the former ones are kept with the former mesh.
            for row in rows:
                if row[0] == "file" and row[1].startswith(f"textures/a{slot}_") and (imports / row[1]).is_file():
                    old = backup / row[1]
                    old.parent.mkdir(parents=True, exist_ok=True)
                    atomic_link(imports / row[1], old)
            for rel, data in files.items():
                target = imports / rel
                exists = target.is_file()
                if exists and target.read_bytes() == data:
                    continue
                old = backup / rel if exists else None
                if old:
                    old.parent.mkdir(parents=True, exist_ok=True)
                    atomic_link(target, old)
                atomic_write(target, data)
                changed.append((target, old))
            if slot not in by_slot:
                continue
            for level in (framework / "assets").glob("level_*"):
                if not (level / model_path).is_file():
                    continue
                for rel in files:
                    cached = level / rel
                    source = imports / rel
                    if cached.is_file() and os.path.samefile(source, cached):
                        continue
                    previous = backup / "assets" / level.name / rel if cached.is_file() else None
                    if previous:
                        previous.parent.mkdir(parents=True, exist_ok=True)
                        atomic_link(cached, previous)
                    cached.parent.mkdir(parents=True, exist_ok=True)
                    atomic_link(source, cached)
                    changed.append((cached, previous))
        if catalogue.read_text(encoding="utf-8") != before:
            raise RuntimeError("The catalogue changed during installation. Retry the import.")
        lines = [line for line in before.splitlines()
                 if not line.startswith(tuple(removed_prefixes)) and line not in removed_models]
        atomic_write(catalogue, ("\n".join(lines + additions) + "\n").encode("utf-8"))
    except Exception:
        for path, old in reversed(changed):
            if old is not None:
                atomic_link(old, path)
        # Newly staged files are inert until their catalogue rows are published.
        raise


def remove_looks(framework, workdir, archive, slots):
    """Delete imported looks from the game: catalogue rows, meshes, textures, caches and logs."""
    imports = framework / "imports"
    catalogue = imports / "catalogue.txt"
    before = catalogue.read_text(encoding="utf-8")
    prefixes, models = [], set()
    for slot in slots:
        prefixes += [f"look|uai{slot}|", f"class|{6000 + slot}|", f"file|textures/a{slot}_"]
        models.add(f"file|mobys/moby_{6000 + slot}.glb")
    dropped = {line for line in before.splitlines() if line.startswith(tuple(prefixes)) or line in models}
    kept = [line for line in before.splitlines() if line not in dropped]
    if dropped:
        atomic_write(catalogue, ("\n".join(kept) + "\n").encode("utf-8"))
    roots = [imports] + [level for level in (framework / "assets").glob("level_*")]
    if archive:
        roots.append(archive / "imports")
    for root in roots:
        for slot in slots:
            for path in [root / f"mobys/moby_{6000 + slot}.glb", *(root / "textures").glob(f"a{slot}_*")]:
                if path.is_file():
                    path.unlink()
    for slot in slots:
        (workdir / f"look-{slot}.log").unlink(missing_ok=True)
        (workdir / f"Motion/{slot}.mot").unlink(missing_ok=True)
    print(f"Deleted look(s) {', '.join(map(str, sorted(slots)))} from the game.", flush=True)


def remove_missing(framework, workdir, archive, ledger, records, current):
    """Delete the looks of models removed from Models, and of outfits taken out of a settings file.

    A removed model also loses its settings file and the OBJ kept in "Sources OBJ".
    """
    gone = {name: item for name, item in records.items()
            if name.split("#", 1)[0] not in current or item.get("inactive")}
    if not gone:
        return records
    remove_looks(framework, workdir, archive, {item["slot"] for item in gone.values()})
    inbox, store = workdir / "Models", workdir / "Sources OBJ"
    for path in {name.split("#", 1)[0] for name in gone} - current:
        source = inbox / path
        print(f"{source.name} was removed from Models.", flush=True)
        source.with_suffix(source.suffix + ".json").unlink(missing_ok=True)
        obj = (store / path).with_suffix(".obj")
        if obj.is_file():
            for piece in [*obj_libraries(obj), obj]:
                piece.unlink(missing_ok=True)
            for folder in [obj.parent, *obj.parent.parents]:
                if folder == store or store not in folder.parents or any(folder.iterdir()):
                    break
                folder.rmdir()
    records = {name: item for name, item in records.items() if name not in gone}
    save_json(ledger, records)
    return records


IMPORTED = re.compile(r"mobys/moby_62(3[2-9]|4\d|5[0-5])\.glb|textures/a2(3[2-9]|4\d|5[0-5])_[0-9a-f]{8}_\d{3}\.png")


def catalogue_files(framework):
    rows = rows_of((framework / "imports/catalogue.txt").read_text(encoding="utf-8"))
    return {row[1].lower() for row in rows if row[0] == "file"}


def drop_leftovers(framework, archive):
    """Delete the files of earlier imports that no look in the catalogue uses any more.

    Texture names change with every import of a model, so the former ones would pile up in
    imports, in every level folder and in the archive. Only names this tool gives are touched.
    """
    wanted = catalogue_files(framework)
    if not wanted:
        return 0
    dropped = set()
    for root in [framework / "imports", *(framework / "assets").glob("level_*"), *([archive / "imports"] if archive else [])]:
        for folder in ("mobys", "textures"):
            if not (root / folder).is_dir():
                continue
            for name in os.listdir(root / folder):
                rel = f"{folder}/{name}".lower()
                if rel not in wanted and IMPORTED.fullmatch(rel):
                    (root / rel).unlink()
                    dropped.add(rel)
    if dropped:
        print(f"Deleted {len(dropped)} file(s) of earlier imports that no look uses.", flush=True)
    return len(dropped)


def share_archive(framework, archive):
    """Make the archive's identical copies hard links, so each model is stored once on the disk."""
    if not archive or not (archive / "imports").is_dir():
        return
    shared = 0
    for rel in catalogue_files(framework):
        source, copy = framework / "imports" / rel, archive / "imports" / rel
        if (not source.is_file() or not copy.is_file() or os.path.samefile(source, copy)
                or source.stat().st_size != copy.stat().st_size or source.read_bytes() != copy.read_bytes()):
            continue
        atomic_link(source, copy)
        shared += 1
    if shared:
        print(f"Shared {shared} archived file(s) with the game folder.", flush=True)


def trim_backups(backups):
    """Keep only the backup of the last import: the models themselves stay in Models."""
    made = sorted(p for p in backups.glob("*-look-*") if p.is_dir() and re.fullmatch(r"\d{8}-\d{6}-\d{6}-look-\d{3}", p.name))
    for old in made[:-1]:
        shutil.rmtree(old)


def keep_report(stage, workdir, name):
    """Puts the report of a model where its owner can read it, and tells what to check."""
    report = stage / "report.txt"
    if not report.is_file():
        return
    text = report.read_text(encoding="utf-8")
    folder = workdir / "Reports"
    folder.mkdir(exist_ok=True)
    file = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")[:100] or "Model"
    atomic_write(folder / f"{file}.txt", text.replace("\n", "\r\n").encode("utf-8-sig"))
    for line in text.split("\n\n")[1].splitlines()[1:]:
        if re.match(r"  \d+\. ", line):
            print("  To check: " + line.split(". ", 1)[1], flush=True)
    report.unlink()


def trim_reports(workdir, sources, inbox):
    """Deletes the reports of models that are gone."""
    names = tuple(re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", source.stem if source.parent == inbox else source.parent.name).strip(" .")[:100]
                  for source in sources)
    for report in (workdir / "Reports").glob("*.txt"):
        if not report.stem.startswith(names or ("\0",)):
            report.unlink()


def sync_archive(framework, archive):
    if not archive or not (archive / "pack.json").is_file():
        return
    catalogue = framework / "imports/catalogue.txt"
    saved = archive / "imports/catalogue.txt"
    current = catalogue.read_bytes()
    receipt_path = archive / "pack.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    rows = rows_of(current.decode("utf-8"))
    paths = {row[1] for row in rows if row[0] == "file"}
    auto_meshes = {f"mobys/moby_{6000 + int(row[2])}.glb"
                   for row in rows if row[0] == "look" and re.fullmatch(r"uai\d{3}", row[1])}
    if not auto_meshes:
        return
    if (saved.read_bytes() == current and paths == set(receipt["sha256"])
            and all(sha256((framework / "imports" / p).read_bytes()).hexdigest() == receipt["sha256"].get(p)
                    for p in auto_meshes)):
        return
    manifest = json.loads((framework / "openrac-mod.json").read_text(encoding="utf-8"))
    if manifest["version"] != receipt["frameworkVersion"]:
        raise ValueError("The archive uses a different framework version.")
    hashes = {}
    for rel in sorted(paths):
        path = Path(rel)
        if path.parent not in (Path("mobys"), Path("textures")):
            raise ValueError(f"Unexpected catalogue path {rel}")
        source = (framework / "imports" / path).read_bytes()
        target = archive / "imports" / path
        hashes[rel] = sha256(source).hexdigest()
        if receipt["sha256"].get(rel) != hashes[rel] or not target.is_file():
            atomic_write(target, source)
    receipt["looks"] = sum(row[0] == "look" for row in rows)
    receipt["localLooks"] = sum(row[0] == "class" and row[2:] == ["local model"] for row in rows)
    receipt["sha256"] = hashes
    atomic_write(saved, current)
    save_json(receipt_path, receipt)


SETTINGS_TEMPLATE = {
    "_help": ("Settings of this model. uniform_scale: overall size (1.0 = Ratchet's size), the shape stays the same. "
               "dimensions: size of each part listed in \"_adjustable_parts\" (1.0 = as made, 1.2 = 20 % more; chest and hips go from 0.7 to 1.2), used only with \"reshape\": true. "
               "animate_face: the character blinks and opens its mouth with Ratchet, even without this line; false = still face. "
               "animate_hair: true = its hair moves; hair_softness: 1.0 = normal, 2.0 = softer, 0.5 = stiffer. Both need a model with expressions and hair bones. "
               "forward_offset: moves the model forward (positive) or back (negative), 1.0 = about a tenth of its height. "
               "materials: the PNG picture of each part, beside the model: edit it to change the colour in the game, or delete it to have it made again. write_textures: false = stop writing them. "
               "force_opaque_textures: true = no part is see-through, for a model that is invisible or full of holes; false = only the clear cases are corrected. bake_details: true = draws the relief, occlusion and metal maps into the colours, which the game does not do; a number from 0 to 2 sets how much. "
               "Changes are imported the next time the game starts. The Reports folder, beside Models, tells how each import went."),
    "uniform_scale": 1.0,
    "forward_offset": 0.0,
    "animate_face": True,
    "animate_hair": False,
    "hair_softness": 1.0,
    "force_opaque_textures": False,
    "bake_details": True,
    "reshape": False,
    "dimensions": {"torso": 1.0, "arms": 1.0, "legs": 1.0, "feet": 1.0, "head": 1.0},
}


def create_settings(sources):
    """Give every model a settings file beside it, to edit by hand. Returns the models that had none."""
    created = []
    for source in sources:
        sidecar = source.with_suffix(source.suffix + ".json")
        if not sidecar.exists():
            save_json(sidecar, SETTINGS_TEMPLATE)
            print(f"Created the settings file {sidecar.name}.", flush=True)
            created.append(source)
    return created


PART_NAMES = {"head": "head", "torso": "torso", "chest": "chest", "hips": "hips and buttocks", "arms": "arms", "hands": "hands", "legs": "legs",
              "feet": "feet"}


def describe_parts(source, found, guessed):
    """Lists in the settings file the parts this very model lets one resize, each with its size."""
    sidecar = source.with_suffix(source.suffix + ".json")
    options = settings_of(source)
    sizes = options.get("dimensions") if isinstance(options.get("dimensions"), dict) else {}
    after = {part: size for part, size in sizes.items() if part in found or size != 1.0}
    for part in PART_NAMES:
        if part in found and part not in after:
            after[part] = after.get("arms", 1.0) if part == "hands" else 1.0
    after = {part: after[part] for part in (*PART_NAMES, *after) if part in after}
    listed = {part: PART_NAMES[part] + (" (approximate: this model has no skeleton)" if guessed else "")
              for part in PART_NAMES if part in found}
    updated = {"_help": SETTINGS_TEMPLATE["_help"]}
    for name, value in options.items():
        if name in OLD_HELP:
            continue
        if name not in ("_help", "_adjustable_parts", "dimensions"):
            if not name.startswith("_") and "_adjustable_parts" not in updated:
                updated["_adjustable_parts"] = listed
            updated[name] = value
        elif name == "_help":
            updated["_help"] = SETTINGS_TEMPLATE["_help"]
        elif name == "dimensions":
            updated["dimensions"] = after
    updated.setdefault("_adjustable_parts", listed)
    updated.setdefault("reshape", False)
    updated.setdefault("dimensions", after)
    if json.dumps(updated) != json.dumps(options):
        save_json(sidecar, updated)
        return True
    return False


# What earlier versions, in French, called the list of pieces, a piece that is shown, and their help.
OLD_PIECES, OLD_WORN, OLD_HELP = "_pieces_disponibles", "porte", ("_aide", "_aide_pieces", "_parties_reglables")
PIECES_HELP = ("Clothes and parts of the model: \"worn\" = shown by default, \"hidden\" = hidden by default. To take a "
               "piece off, put its name in \"exclude\". To add a hidden piece, put its name in \"show\". To choose the "
               "exact list, put the names in \"pieces\". For several outfits, put these settings in a list named "
               "\"outfits\", each with an \"id\" and a \"label\".")


def describe_pieces(sources):
    """List the meshes of each model in its settings file, once, so they can be shown or hidden."""
    script = Path(__file__).with_name("list-pieces.py")
    for source in sources:
        sidecar = source.with_suffix(source.suffix + ".json")
        try:
            options = json.loads(sidecar.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if not isinstance(options, dict) or "_available_pieces" in options or OLD_PIECES in options:
            continue
        result = subprocess.run([str(blender_path()), "--background", "--factory-startup", "--disable-autoexec",
                                 "--python", str(script), "--", str(source)],
                                capture_output=True, text=True, encoding="utf-8", errors="replace",
                                creationflags=subprocess.CREATE_NO_WINDOW)
        line = next((l for l in result.stdout.splitlines() if l.startswith("PIECES ")), None)
        if line is None:
            continue
        updated = {}
        for name, value in options.items():
            updated[name] = value
            if name == "_help":
                updated["_help_pieces"] = PIECES_HELP
                updated["_available_pieces"] = json.loads(line[7:])
        if "_available_pieces" not in updated:
            updated = {"_help_pieces": PIECES_HELP, "_available_pieces": json.loads(line[7:])} | updated
        updated.setdefault("exclude", [])
        updated.setdefault("show", [])
        save_json(sidecar, updated)
        print(f"Listed the pieces of {source.name} in {sidecar.name}.", flush=True)


def settings_of(source):
    sidecar = source.with_suffix(source.suffix + ".json")
    options = json.loads(sidecar.read_text(encoding="utf-8-sig"))
    if not isinstance(options, dict):
        raise ValueError("The settings file must hold one { } block.")
    return options


def hide_private(sources):
    """The list of pieces the shared code makes, without the parts that stay out of the game."""
    for source in sources:
        sidecar = source.with_suffix(source.suffix + ".json")
        try:
            options = json.loads(sidecar.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        listed = options.get("_available_pieces") if isinstance(options, dict) else None
        if isinstance(listed, dict) and any(PRIVATE.search(name) for name in listed):
            options["_available_pieces"] = {name: how for name, how in listed.items() if not PRIVATE.search(name)}
            save_json(sidecar, options)


def dress(sources):
    """A model often comes with clothes its author has hidden: a new skin starts with something on, above and below."""
    for source in sources:
        try:
            options = settings_of(source)
        except (OSError, ValueError):
            continue
        listed = options.get("_available_pieces", options.get(OLD_PIECES))
        if not isinstance(listed, dict) or options.get("show") or options.get("pieces") or options.get("outfits"):
            continue
        clothes = {name: how for name, how in listed.items() if not DETAIL.search(name)}
        worn = [name for name, how in clothes.items() if how in ("worn", OLD_WORN)]
        spare = [name for name, how in clothes.items() if how not in ("worn", OLD_WORN)]
        # An open jacket is no top, and what goes under is worn only when there is nothing else.
        for half, others in ((LOWER, (UNDER,)), (UPPER, (OUTER, UNDER))):
            if any(half.search(name) or WHOLE.search(name) for name in worn):
                continue
            kinds = (half, WHOLE, *(kind for kind in others if not any(kind.search(name) for name in worn)))
            found = next((name for kind in kinds for name in spare if kind.search(name)), None)
            if found is not None:
                worn.append(found)
                spare.remove(found)
        added = [name for name in worn if listed[name] not in ("worn", OLD_WORN)]
        if added:
            options["show"] = added
            options["body_under"] = added
            save_json(source.with_suffix(source.suffix + ".json"), options)
            print(f"{source.name}: clothes hidden in the file are put on: {', '.join(added)}.", flush=True)


def adopt_moved(records, key, current):
    """Keep the looks of a model whose file was moved to another folder of Models."""
    if any(name == key or name.startswith(key + "#") for name in records):
        return False
    filename = key.rsplit("/", 1)[-1]
    gone = {name.split("#", 1)[0] for name in records
            if name.split("#", 1)[0].rsplit("/", 1)[-1] == filename} - current
    if len(gone) != 1:
        return False
    old = gone.pop()
    for name in [name for name in records if name == old or name.startswith(old + "#")]:
        records[key + name[len(old):]] = records.pop(name)
    print(f"{filename} was moved: it keeps its looks.", flush=True)
    return True


def obj_libraries(obj):
    """The MTL files an OBJ names, as they sit beside it."""
    names = set()
    with obj.open(encoding="utf-8", errors="replace") as lines:
        for line in lines:
            if line.startswith("mtllib "):
                names.update(line.split(None, 1)[1].split())
    return [obj.parent / name for name in names if (obj.parent / name).is_file()]


def convert_obj_models(inbox, workdir, ledger):
    """Turn each OBJ of Models into a .blend beside it, so it is easier to open and edit.

    The settings file and the recorded looks follow the new file. The OBJ and its MTL move
    to "Sources OBJ" so they are not imported twice. Set "convert_to_blend": false in the
    OBJ's settings file to keep importing the OBJ itself.
    """
    objs = sorted(p for p in inbox.rglob("*") if p.is_file() and p.suffix.lower() == ".obj")
    if not objs:
        return
    script = Path(__file__).with_name("obj-to-blend.py")
    store = workdir / "Sources OBJ"
    for obj in objs:
        sidecar = obj.with_suffix(obj.suffix + ".json")
        try:
            options = json.loads(sidecar.read_text(encoding="utf-8-sig")) if sidecar.is_file() else {}
        except ValueError:
            options = {}
        blend = obj.with_suffix(".blend")
        if (isinstance(options, dict) and options.get("convert_to_blend") is False) or blend.exists():
            continue
        print(f"Converting {obj.name} to {blend.name}...", flush=True)
        result = subprocess.run([str(blender_path()), "--background", "--factory-startup", "--disable-autoexec",
                                 "--python-exit-code", "1", "--python", str(script), "--", str(obj), str(blend)],
                                capture_output=True, text=True, encoding="utf-8", errors="replace",
                                creationflags=subprocess.CREATE_NO_WINDOW)
        for line in result.stdout.splitlines():
            if line.startswith("Missing textures"):
                print(f"  {line}", flush=True)
        if result.returncode or not blend.is_file():
            blend.unlink(missing_ok=True)
            print(f"  The conversion failed; {obj.name} is imported as it is.", flush=True)
            continue
        if sidecar.is_file():
            os.replace(sidecar, blend.with_suffix(".blend.json"))
        records = json.loads(ledger.read_text(encoding="utf-8")) if ledger.is_file() else {}
        old = obj.relative_to(inbox).as_posix().casefold()
        new = blend.relative_to(inbox).as_posix().casefold()
        moved = [name for name in records if name == old or name.startswith(old + "#")]
        for name in moved:
            records[new + name[len(old):]] = records.pop(name)
        if moved:
            save_json(ledger, records)
        target = store / obj.parent.relative_to(inbox)
        target.mkdir(parents=True, exist_ok=True)
        others = [p for p in objs if p != obj and p.parent == obj.parent and p.exists()]
        shared = {lib for other in others for lib in obj_libraries(other)}
        for piece in [obj] + [lib for lib in obj_libraries(obj) if lib not in shared]:
            os.replace(piece, target / piece.name)
        print(f"  {blend.name} is ready; the OBJ is kept in {target}.", flush=True)


def run(args):
    inbox = args.workdir / "Models"
    inbox.mkdir(parents=True, exist_ok=True)
    ledger = args.workdir / "imports.json"
    if (not ledger.is_file() and not ready_looks.has_looks(args.workdir)
            and not any(p.is_file() and p.suffix.lower() in FORMATS for p in inbox.rglob("*"))):
        print(f"Copy a Blender, FBX, glTF or OBJ model into {inbox}.")
        return 0
    with import_lock(args.workdir / "import.lock") as acquired:
        if not acquired:
            print("An import is already running.")
            return 0
        convert_obj_models(inbox, args.workdir, ledger)
    sources = sorted(p for p in inbox.rglob("*") if p.is_file() and p.suffix.lower() in FORMATS)
    created = create_settings(sources)
    describe_pieces(sources)
    hide_private(created)
    dress(created)
    sys.path.insert(0, str(args.framework / "assets/Import Looks"))
    from msf_parts import Glb

    reference_bytes = (args.framework / "imports/mobys/moby_6001.glb").read_bytes()
    reference = Glb(reference_bytes)
    catalogue = args.framework / "imports/catalogue.txt"
    failures = 0
    updated = 0
    project_folders = {source.parent for source in sources} | {look.parent for look in inbox.rglob("*.look")}

    def sign(source):
        """What a model and the files beside it look like now, without those of a model in a folder inside."""
        inner = {folder for folder in project_folders if source.parent in folder.parents}
        beside = sorted(p for p in source.parent.rglob("*") if p.is_file() and p.suffix.lower() in SUPPORT
                        and not inner.intersection(p.parents))
        return fingerprint(source, beside, reference_bytes)

    with import_lock(args.workdir / "import.lock") as acquired:
        if not acquired:
            print("An import is already running.")
            return 0
        records = json.loads(ledger.read_text(encoding="utf-8")) if ledger.is_file() else {}
        current = {source.relative_to(inbox).as_posix().casefold() for source in sources}
        signatures, given = {source: sign(source) for source in sources}, set()
        for source in sources:
            try:
                key = source.relative_to(inbox).as_posix().casefold()
                if adopt_moved(records, key, current):
                    save_json(ledger, records)
                signature = signatures[source]
                gives = settings_of(source).get("write_textures", True) is True and not WITHOUT_PICTURES.search(key)
                before = catalogue.read_text(encoding="utf-8")
                rows = rows_of(before)
                source_records = {name: value for name, value in records.items()
                                  if (name == key or name.startswith(key + "#")) and not value.get("inactive")}
                installed = {int(row[2]) for row in rows if row[0] == "look" and re.fullmatch(r"uai\d{3}", row[1])}
                if source_records and all(item.get("digest") == signature and item["slot"] in installed
                                          and (not gives or item.get("pictures") == PICTURES)
                                          for item in source_records.values()):
                    continue
                with TemporaryDirectory(prefix="fitting-", dir=args.workdir) as stage_dir:
                    stage = Path(stage_dir)
                    builder = Path(__file__).with_name("convert-auto-model.py")
                    command = [str(blender_path()), "--background", "--factory-startup", "--disable-autoexec",
                               "--python-exit-code", "1", "--python", str(builder), "--",
                               str(source), str(args.framework), str(stage)]
                    looks = []
                    sidecar = source.with_suffix(source.suffix + ".json")
                    if sidecar.is_file():
                        options = json.loads(sidecar.read_text(encoding="utf-8-sig"))
                        if not isinstance(options, dict):
                            raise ValueError("The model options must be a JSON object")
                        variants = options.get("outfits")
                        if variants is not None:
                            if not isinstance(variants, list) or not variants:
                                raise ValueError("outfits must be a nonempty list")
                            looks = [{"id": outfit["id"], "label": outfit.get("label", outfit["id"])}
                                     for outfit in variants]
                    if not looks and source.suffix.lower() == ".blend":
                        listing = stage / "outfits.json"
                        convert(command + ["--list-outfits", str(listing)], args.workdir / f"{source.stem}-outfits.log")
                        looks = json.loads(listing.read_text(encoding="utf-8"))
                    ids = [row["id"] for row in looks]
                    if (any(not isinstance(i, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", i) for i in ids)
                        or len(set(ids)) != len(ids)):
                        raise ValueError("Outfit IDs must be unique lowercase names with letters, numbers, _ or -")
                    pending = {name: value.copy() for name, value in records.items()}
                    plan = []
                    if looks and key in pending:
                        primary = key + "#" + looks[0]["id"]
                        if primary not in pending:
                            pending[primary] = pending.pop(key)
                    for variant in looks or [{}]:
                        variant_key = key + "#" + variant["id"] if variant else key
                        if variant_key not in pending:
                            pending[variant_key] = {"slot": choose_slot(rows, pending)}
                        item = pending[variant_key]
                        slot = item["slot"]
                        if slot not in installed:
                            rows.append(["look", f"uai{slot}", str(slot)])
                        plan.append((variant_key, slot, variant))
                    assets, pictures, motions, found, guessed = [], [], {}, set(), False
                    for variant_key, slot, variant in plan:
                        label = look_label(source, inbox, variant.get("label"))
                        print(f"Importing {label} as look {slot}...", flush=True)
                        selector = ["--outfit", variant["id"]] if variant else []
                        (stage / "motion.bin").unlink(missing_ok=True)
                        convert(command + [str(6000 + slot), f"a{slot}_{signature[:8]}", *selector],
                                args.workdir / f"look-{slot}.log")
                        keep_report(stage, args.workdir, (source.stem if source.parent == inbox else source.parent.name)
                                    + (f" - {variant['id']}" if variant else ""))
                        assets.append((slot, label, import_files(stage, reference, slot)))
                        motions[slot] = (stage / "motion.bin").read_bytes() if (stage / "motion.bin").is_file() else None
                        sizes = json.loads((stage / "parts.json").read_text(encoding="utf-8"))
                        found.update(sizes["parts"])
                        guessed |= sizes["guessed"]
                        listed = json.loads((stage / "pictures.json").read_text(encoding="utf-8"))
                        pictures += [(stage / "textures" / name, about) for name, about in listed.items()]
                        pending[variant_key] = {"slot": slot}
                    selected_keys = {name for name, _, _ in plan}
                    for name in source_records.keys() - selected_keys:
                        if name in pending:
                            pending[name]["inactive"] = True
                    save_json(ledger, pending)
                    records = pending
                    publish(args.framework, args.workdir / "Backups", before, assets)
                    for slot, motion in motions.items():
                        if motion is None:
                            (args.workdir / f"Motion/{slot}.mot").unlink(missing_ok=True)
                        else:
                            atomic_write(args.workdir / f"Motion/{slot}.mot", motion)
                    for name, _, _ in plan:
                        records[name]["digest"] = signature
                        if gives:
                            records[name]["pictures"] = PICTURES
                    save_json(ledger, records)
                    updated += len(assets)
                    if describe_parts(source, found, guessed):
                        given.add(source.parent)
                    if gives:
                        given.add(source.parent)
                        try:
                            give_pictures(source, source.stem if source.parent == inbox else source.parent.name, pictures)
                        except (OSError, ValueError) as error:
                            print(f"  {source.name}: its pictures could not be written: {error}", flush=True)
                    print(f"Imported {len(assets)} look(s) from {source.name}. Available in the game (restart it if it is open).")
            except (OSError, ValueError, RuntimeError, KeyError) as error:
                failures += 1
                print(f"{source.name}: {error}", file=sys.stderr, flush=True)
        records = json.loads(ledger.read_text(encoding="utf-8")) if ledger.is_file() else {}
        # The pictures written beside a model are no change to import again.
        for source in sources:
            if given.intersection({source.parent, *source.parent.parents}):
                key = source.relative_to(inbox).as_posix().casefold()
                for name, item in records.items():
                    if (name == key or name.startswith(key + "#")) and item.get("digest") == signatures[source]:
                        item["digest"] = sign(source)
        if given:
            save_json(ledger, records)
        try:
            remove_missing(args.framework, args.workdir, args.archive, ledger, records, current)
        except (OSError, ValueError) as error:
            failures += 1
            print(f"Could not remove a deleted model: {error}", file=sys.stderr, flush=True)
        try:
            failures += ready_looks.sync(args.framework, args.workdir, args.archive)
        except (OSError, ValueError, KeyError) as error:
            failures += 1
            print(f"The looks that are already made could not be checked: {error}", file=sys.stderr, flush=True)
        sync_archive(args.framework, args.archive)
        try:
            trim_reports(args.workdir, sources, inbox)
            drop_leftovers(args.framework, args.archive)
            share_archive(args.framework, args.archive)
            trim_backups(args.workdir / "Backups")
        except OSError as error:
            print(f"Could not clean up earlier imports: {error}", file=sys.stderr, flush=True)
    print(f"{updated} imported or updated, {failures} failed.", flush=True)
    return int(bool(failures))


def convert(command, report):
    with report.open("w", encoding="utf-8") as log:
        result = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT,
                                creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise RuntimeError(f"Blender could not convert this model. See {report}.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    default_framework = Path(__file__).resolve().parents[2] / "rac2-model-swap-framework"
    parser.add_argument("--framework", type=Path, default=default_framework)
    parser.add_argument("--workdir", type=Path)
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--background", action="store_true")
    args = parser.parse_args()
    if args.workdir is None:
        packs = args.framework.parents[4] / "local-model-packs"
        args.workdir = packs / "rac2-auto-import"
        args.archive = args.archive or packs / "rac2-character-models"
    if args.background:
        args.workdir.mkdir(parents=True, exist_ok=True)
        with (args.workdir / "Latest import.log").open("w", encoding="utf-8") as output:
            sys.stdout = sys.stderr = output
            try:
                result = run(args)
            except Exception as error:
                print(error, file=sys.stderr)
                result = 1
        sys.exit(result)
    sys.exit(run(args))
