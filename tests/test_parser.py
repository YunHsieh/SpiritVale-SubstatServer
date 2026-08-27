"""Parsing the catalog's HTML-flavoured stat strings."""

from __future__ import annotations

import pytest

from spiritvale.market.parser import parse_stat_line, parse_stat_lines, strip_html
from spiritvale.stats import normalize_stat_key


def test_strip_html_keeps_visible_text():
    raw = 'Atk: <span style="font-weight: bold; color: green">+20</span>'
    assert strip_html(raw) == "Atk: +20"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Atk Spd", "atk_spd"),
        ("ASPD", "atk_spd"),
        ("M.Atk", "matk"),
        ("MpCost", "mp_cost"),
        ("All Stats", "all_stats"),
        ("Critical Damage", "crit_damage"),
    ],
)
def test_stat_aliases_fold_to_one_key(raw, expected):
    assert normalize_stat_key(raw) == expected


def test_parses_value_and_per_refine():
    parsed = parse_stat_line(
        'Atk: <span style="color: green">+20</span> <span>+2 per refine</span>'
    )
    assert parsed is not None
    assert parsed.stat == "atk"
    assert parsed.value == 20
    assert parsed.per_refine == 2
    assert not parsed.percent


def test_parses_percent_and_negative():
    parsed = parse_stat_line('Mp: <span style="color: red">-15%</span>')
    assert parsed is not None
    assert parsed.value == -15
    assert parsed.percent


def test_parses_a_range():
    parsed = parse_stat_line("Str: +2~3")
    assert parsed is not None
    assert (parsed.min_value, parsed.max_value) == (2, 3)


def test_parses_an_inverted_range():
    parsed = parse_stat_line("Mp Cost: -7 ~ -10")
    assert parsed is not None
    assert (parsed.min_value, parsed.max_value) == (-7, -10)


def test_line_without_a_colon():
    parsed = parse_stat_line("Shadow Step Damage <span>+15%</span>")
    assert parsed is not None
    assert parsed.value == 15
    assert not parsed.known  # skill-specific line, not in the canonical vocabulary


def test_flavour_text_is_dropped():
    assert parse_stat_line("A blade touched by silence.") is None
    assert parse_stat_line("") is None


def test_parse_stat_lines_filters_none():
    lines = ["Atk: +20", "no numbers here", "Mp: -15%"]
    assert len(parse_stat_lines(lines)) == 2
