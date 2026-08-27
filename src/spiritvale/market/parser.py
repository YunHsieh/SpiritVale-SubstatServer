"""Parse the catalog's HTML-flavoured stat strings into structured numbers.

The catalog ships stat lines already marked up for the website, e.g.::

    'Atk: <span style="...">+20</span> <span style="...">+2 per refine</span>'
    'Shadow Step Cooldown: <span style="...">-1s</span>'
    'Mp: <span style="...">-15%</span>'

so every consumer would otherwise re-implement the same regex.  This module does
it once and returns canonical stat keys.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass

from ..stats import is_known_stat, normalize_stat_key, stat_def

_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")
_PER_REFINE = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*(%?)\s*per\s+refine", re.IGNORECASE)
_RANGE = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*(?:~|–|—|-{1,2}>?|to)\s*([+-]?\d+(?:\.\d+)?)")
_NUMBER = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*(%?)")


def strip_html(text: str) -> str:
    """Drop tags and collapse whitespace, keeping the visible text."""
    return _WS.sub(" ", html.unescape(_TAG.sub(" ", text or ""))).strip()


@dataclass(slots=True)
class ParsedStat:
    stat: str
    label: str
    value: float | None
    min_value: float | None
    max_value: float | None
    percent: bool
    per_refine: float | None
    text: str
    known: bool


def parse_stat_line(line: str) -> ParsedStat | None:
    """Turn one catalog stat string into a :class:`ParsedStat`.

    Returns ``None`` for lines that carry no number at all (pure flavour text or
    ``"Grants Lv.1 ?"`` placeholders), so callers can just filter falsy results.
    """
    text = strip_html(line)
    if not text:
        return None

    per_refine: float | None = None
    refine_match = _PER_REFINE.search(text)
    if refine_match:
        per_refine = float(refine_match.group(1))
        text_wo_refine = text[: refine_match.start()] + text[refine_match.end() :]
    else:
        text_wo_refine = text

    # "Atk: +20" -> name "Atk"; "Shadow Step Damage +15%" -> name "Shadow Step Damage"
    if ":" in text_wo_refine:
        name_part, value_part = text_wo_refine.split(":", 1)
    else:
        split = _NUMBER.search(text_wo_refine)
        if not split:
            return None
        name_part = text_wo_refine[: split.start()]
        value_part = text_wo_refine[split.start() :]

    name = name_part.strip(" .:-")
    if not name:
        return None

    percent = "%" in value_part
    min_value = max_value = value = None

    range_match = _RANGE.search(value_part)
    if range_match:
        min_value = float(range_match.group(1))
        max_value = float(range_match.group(2))
    else:
        number_match = _NUMBER.search(value_part)
        if number_match:
            value = float(number_match.group(1))
            percent = percent or bool(number_match.group(2))

    if value is None and min_value is None and per_refine is None:
        return None

    key = normalize_stat_key(name)
    definition = stat_def(key)
    return ParsedStat(
        stat=definition.key,
        label=definition.label if definition.key == key else name,
        value=value,
        min_value=min_value,
        max_value=max_value,
        percent=percent or definition.percent,
        per_refine=per_refine,
        text=text,
        known=is_known_stat(key),
    )


def parse_stat_lines(lines: list[str] | None) -> list[ParsedStat]:
    return [p for p in (parse_stat_line(line) for line in (lines or [])) if p is not None]
