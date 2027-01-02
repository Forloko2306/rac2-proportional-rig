"""The pictures given with each imported model: what each part is coloured with, beside the model, to be changed by hand."""

import json
import os
from pathlib import Path
import re
import unicodedata


PICTURES = 1  # Raised when the pictures given with each model have to be made again.
# These models get no pictures beside them.
WITHOUT_PICTURES = re.compile(r"ellen[ _-]?joe", re.I)
PRIVATE = re.compile(r"genital|futa|penis|vagin|vulva|testic|nipple|anus|dildo|\bdick|\bcock\b|pussy|clitor|\bmy_?ass\b", re.I)
# In this order: a picture the face shares with the eyes is the face's.
KINDS = (("Face", re.compile(r"face|\bhead\b|skull", re.I)),
         ("Eyes", re.compile(r"eyes?(?!.?(?:lash|brow|shadow|lid|hair|white|ui\b))(?![a-z])|pupil|iris|cornea", re.I)),
         ("Body", re.compile(r"body(?!.?(?:suit|stocking))|skin\b", re.I)),
         ("Hair", re.compile(r"(?<!eye)(?<!eye )hair(?!.?shadow)|fringe|bangs|\bmane\b", re.I)))
EMPTY_WORDS = {"mat", "material", "m", "mi", "actor", "nsfw", "sfw", "updated", "new"}
HIDDEN = re.compile(PRIVATE.pattern + r"|pube|pubic", re.I)
SMALL = .01  # A picture for less than this part of the model is not worth a file, but for the eyes and the like.


def plain(text, most):
    """What the game's letters can show."""
    text = unicodedata.normalize("NFKD", str(text)).encode("ascii", errors="ignore").decode()
    return re.sub(r"\s+", " ", re.sub(r"[|\x00-\x1f\x7f]", " ", text)).strip()[:most].strip()


def settings_of(sidecar):
    options = json.loads(sidecar.read_text(encoding="utf-8-sig"))
    if not isinstance(options, dict):
        raise ValueError("The settings file must hold one { } block.")
    return options


def write(path, data):
    stage = path.with_name(path.name + ".import-next")
    stage.write_bytes(data)
    os.replace(stage, path)


def already_there(folder, data):
    """The model's own picture file, where this one came from it unchanged."""
    for path in sorted(folder.rglob("*.png")):
        if path.stat().st_size == len(data) and path.read_bytes() == data:
            return path.relative_to(folder).as_posix()
    return None

def own_words(label, title):
    """A material's name for a file, without the model's own name nor the words that say nothing."""
    text = re.sub(r"\.\d{3}$", "", unicodedata.normalize("NFKD", label).encode("ascii", errors="ignore").decode())
    model = [word for word in re.findall(r"[a-z0-9]+", plain(title, 40).lower()) if len(word) > 3]
    words = [word for word in re.findall(r"[A-Za-z0-9]+", text)
             if word.lower() not in EMPTY_WORDS and not any(
                 word.lower().startswith(name) or len(word) > 3 and name.startswith(word.lower()) for name in model)]
    return "_".join(words)[:32].strip("_") or "Part"


def picture_part(labels, title):
    """The part a picture colours, for its file's name, and whether it is one of those people look for."""
    for kind, pattern in KINDS:
        if any(pattern.search(re.sub(r"[_.]", " ", label)) for label in labels):
            return kind, True
    return own_words(labels[0], title), False

def give_pictures(source, title, found):
    """Writes beside the model the pictures its parts are coloured with, and names them in its settings.

    A picture or a setting that is already there stays as it is. One that was deleted is made again.
    """
    sidecar = source.with_suffix(source.suffix + ".json")
    options = settings_of(sidecar)
    chosen = dict(options["materials"]) if isinstance(options.get("materials"), dict) else {}
    model = "_".join(re.findall(r"[A-Za-z0-9]+", plain(title, 40))) or "Model"
    written, used = [], set()
    used |= {picture_part([label], title)[0] for label in chosen}
    owners = {own_words(label, title) for _, about in found for label in about["materials"]}
    for picture, about in sorted(found, key=lambda row: -row[1]["share"]):
        labels = list(about["materials"])
        kind, known = picture_part(labels, title)
        if kind in owners and own_words(labels[0], title) != kind:
            kind = own_words(labels[0], title)  # the part that has this very name keeps it
        if any(HIDDEN.search(label) for label in labels):
            continue
        lost = {}
        for label in labels:
            name = chosen[label].get("texture") if isinstance(chosen.get(label), dict) else None
            if isinstance(name, str) and Path(name).name == name and name.lower().endswith(".png") and not (source.parent / name).exists():
                lost[label] = name
        fresh = [label for label in labels if label not in chosen]
        if about["share"] < SMALL and not known and not about.get("made"):
            fresh = []
        names = set(lost.values())
        if fresh:
            if kind in used:  # a second body or a second pair of eyes goes by its own name
                kind = own_words(labels[0], title)
            data = picture.read_bytes()
            own = already_there(source.parent, data)
            name, number = own or f"{model}_{kind}_Color.png", 2
            while own is None and name in names or own is None and (source.parent / name).exists():
                name, number = f"{model}_{kind}_Color_{number}.png", number + 1
            used.add(kind)
            names.add(name)
            lost |= {label: name for label in fresh}
        for name in names:
            if not (source.parent / name).exists():
                write(source.parent / name, picture.read_bytes())
                written.append(name)
        for label, name in lost.items():
            before = chosen[label] if isinstance(chosen.get(label), dict) else {}
            chosen[label] = {"texture": name} | about["materials"][label] | {k: v for k, v in before.items() if k == "overlay"}
    if written or chosen != options.get("materials", {}):
        options["materials"] = chosen
        write(sidecar, (json.dumps(options, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    if written:
        print(f"  {title}: {len(written)} pictures written beside the model: {', '.join(written)}.", flush=True)
