#!/usr/bin/env python3
"""Extract game-mechanics data from the SpiritVale zh-TW reference site into YAML.

The site (https://spiritvale-zhtw.pages.dev/) ships all of its data as one big
inline JavaScript object.  The mechanics live under the top-level ``"mech"``
key, which is a JSON object literal holding, among other things:

  * ``formulas``    - the array of mechanics entries ({g,k,math,ex,note,p,official})
  * ``damageFlow``  - the ordered player-damage pipeline ({op,src,ex})
  * ``damageIntro`` - the one-paragraph intro shown above that pipeline

This script locates those literals by brace/bracket matching (so it does not
care about the surrounding minified JS), parses them with ``json.loads`` and
writes a stable YAML document.  Re-run it whenever the site is re-downloaded.

Usage:
    python3 scripts/extract_mechanics.py [SOURCE_HTML] [OUTPUT_YAML]

Requires: pyyaml (available in the project .venv).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import yaml

# --- configuration -----------------------------------------------------------

SOURCE_URL = "https://spiritvale-zhtw.pages.dev/"
EXTRACTED_AT = "2026-08-27"  # bump when the site is re-downloaded

DEFAULT_SOURCE = Path(
    "/private/tmp/claude-501/-Users-yun-server-Projects/"
    "36b90ee3-4276-40dc-97e6-fc37f09ca0eb/scratchpad/zhtw.html"
)
DEFAULT_OUTPUT = (
    Path(__file__).resolve().parent.parent / "data" / "game_mechanics.yaml"
)

# Field renames applied to every mechanics entry: source key -> output key.
ENTRY_FIELDS = [
    ("k", "key"),
    ("math", "math"),
    ("ex", "example"),
    ("note", "note"),
    ("p", "explanation"),
    ("official", "official"),
]

# Field renames applied to every damage-flow step.
STEP_FIELDS = [
    ("op", "op"),
    ("src", "source"),
    ("note", "note"),
    ("ex", "example"),
]

OPEN_TO_CLOSE = {"{": "}", "[": "]"}


def normalize_text(value):
    r"""Turn the site's literal two-character ``\n`` markers into real newlines.

    The source JSON escapes them as ``\\n``, so after ``json.loads`` they are a
    backslash followed by ``n`` rather than a line break.  The page treats them
    as line breaks, so the YAML should carry real newlines (dumped as literal
    block scalars).
    """
    if not isinstance(value, str):
        return value
    return value.replace("\\r\\n", "\n").replace("\\n", "\n")


# --- JS literal extraction ---------------------------------------------------


def match_literal(text: str, start: int) -> str:
    """Return the object/array literal that begins at ``text[start]``.

    Scans forward tracking nesting depth while skipping over string contents
    (and their backslash escapes), so braces inside strings never confuse it.
    """
    opener = text[start]
    if opener not in OPEN_TO_CLOSE:
        raise ValueError(f"expected '{{' or '[' at offset {start}, got {opener!r}")

    depth = 0
    in_string = False
    escaped = False
    i = start
    while i < len(text):
        ch = text[i]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch in OPEN_TO_CLOSE:
            depth += 1
        elif ch in ("}", "]"):
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
        i += 1
    raise ValueError(f"unterminated literal starting at offset {start}")


def load_json_value(text: str, key: str, search_from: int = 0) -> object:
    """Find ``"key":`` in ``text`` and json-parse the literal that follows."""
    needle = f'"{key}":'
    idx = text.find(needle, search_from)
    if idx < 0:
        raise KeyError(f'key "{key}" not found in source')
    value_start = idx + len(needle)
    while text[value_start] in " \t\r\n":
        value_start += 1
    literal = match_literal(text, value_start)
    return json.loads(literal)


# --- YAML dumping ------------------------------------------------------------


class _Dumper(yaml.SafeDumper):
    """SafeDumper that keeps mapping order and uses block scalars for text."""

    def increase_indent(self, flow=False, indentless=False):  # noqa: D102
        return super().increase_indent(flow, False)


def _str_representer(dumper: yaml.SafeDumper, data: str):
    if "\n" in data:
        # Real newlines survive round-trips as literal block scalars.
        return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="|")
    return dumper.represent_scalar("tag:yaml.org,2002:str", data)


_Dumper.add_representer(str, _str_representer)


# --- build -------------------------------------------------------------------


def build_document(mech: dict) -> dict:
    entries = mech.get("formulas") or []

    groups: dict[str, list] = {}
    for entry in entries:
        group = entry.get("g") or "其他"
        row = {
            out: normalize_text(entry[src])
            for src, out in ENTRY_FIELDS
            if entry.get(src) not in (None, "")
        }
        groups.setdefault(group, []).append(row)

    steps = [
        {
            out: normalize_text(step[src])
            for src, out in STEP_FIELDS
            if step.get(src) not in (None, "")
        }
        for step in mech.get("damageFlow") or []
    ]

    # Flat key -> math index over every entry, for direct formula lookup.
    formulas = {}
    for entry in entries:
        name = entry.get("k")
        if not name or not entry.get("math"):
            continue
        if name in formulas:  # disambiguate the (currently non-existent) collisions
            name = f"{entry.get('g')}／{name}"
        formulas[name] = normalize_text(entry["math"])

    return {
        "source": SOURCE_URL,
        "extracted_at": EXTRACTED_AT,
        "entry_count": len(entries),
        "groups": groups,
        "damage_flow": {
            "intro": normalize_text(mech.get("damageIntro", "")),
            "steps": steps,
        },
        "formulas": formulas,
    }


def main(argv: list[str]) -> int:
    source = Path(argv[1]) if len(argv) > 1 else DEFAULT_SOURCE
    output = Path(argv[2]) if len(argv) > 2 else DEFAULT_OUTPUT

    text = source.read_text(encoding="utf-8")
    mech = load_json_value(text, "mech")
    if not isinstance(mech, dict):
        raise TypeError('"mech" did not parse to an object')

    doc = build_document(mech)

    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8") as fh:
        fh.write(f"# Generated by scripts/extract_mechanics.py from {SOURCE_URL}\n")
        fh.write("# Do not edit by hand - re-run the script instead.\n")
        yaml.dump(
            doc,
            fh,
            Dumper=_Dumper,
            allow_unicode=True,
            sort_keys=False,
            default_flow_style=False,
            width=4096,
        )

    print(f"wrote {output}")
    print(f"entries: {doc['entry_count']}  damage_flow steps: {len(doc['damage_flow']['steps'])}")
    for group, rows in doc["groups"].items():
        print(f"  {group}: {len(rows)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
