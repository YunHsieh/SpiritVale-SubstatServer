"""擺攤交易所 fee maths."""

from __future__ import annotations

import pytest

from spiritvale.economics import (
    LISTING_FEE_RATE,
    SALE_FEE_RATE,
    ask_price_for_target,
    relist_loss,
    sale_breakdown,
)


def test_documented_example_from_the_game_reference():
    """以 100 萬掛一件並賣出：上架付 5 萬、成交抽 10 萬 → 淨得 85 萬（不含租金）。"""
    breakdown = sale_breakdown(1_000_000, 1, include_rent=False)
    assert breakdown.listing_fee == 50_000
    assert breakdown.sale_fee == 100_000
    assert breakdown.net == 850_000


def test_rent_matters_much_less_when_the_stall_is_full():
    alone = sale_breakdown(1_000_000, 1, listings_sharing_stall=1)
    shared = sale_breakdown(1_000_000, 1, listings_sharing_stall=60)
    assert shared.net > alone.net
    assert shared.take_home_rate > 0.8 > alone.take_home_rate


def test_ask_price_round_trips_to_the_target():
    ask = ask_price_for_target(1_000_000, 1, listings_sharing_stall=60)
    net = sale_breakdown(ask, 1, listings_sharing_stall=60).net
    assert net == pytest.approx(1_000_000, abs=5)


def test_relisting_burns_the_listing_fee_every_time():
    assert relist_loss(1_000_000, 1, 5) == int(1_000_000 * LISTING_FEE_RATE * 5)


def test_fee_rates_match_the_stated_constants():
    assert LISTING_FEE_RATE == 0.05
    assert SALE_FEE_RATE == 0.10


def test_price_is_clamped_to_the_game_limits():
    assert sale_breakdown(10_000_000_000, 1).unit_price == 1_000_000_000
    assert sale_breakdown(0, 1).unit_price == 1
