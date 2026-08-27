"""擺攤交易所 — the stall-exchange fee model.

SpiritVale's player market charges twice, and both are stated game constants:

    上架費   = 單價 × 數量 × 5%     paid the moment you list, non-refundable
    成交手續費 = 成交金額 × 10%      taken from the sale
    攤位租金  = 200,000 / 48 小時
    上架上限  = 60 件, 單價 1 ~ 1,000,000,000

The listing fee being charged upfront and *not* refunded is what makes
overpricing actively expensive: relist a 100M item five times and you have burned
25M without selling anything.  These helpers answer the two questions that
follow — "what do I actually take home?" and "what must I ask to clear a target?"
"""

from __future__ import annotations

from dataclasses import dataclass

LISTING_FEE_RATE = 0.05
SALE_FEE_RATE = 0.10
SELLER_SHARE = 1.0 - SALE_FEE_RATE
STALL_RENT = 200_000
STALL_RENT_HOURS = 48
MAX_LISTINGS = 60
MIN_UNIT_PRICE = 1
MAX_UNIT_PRICE = 1_000_000_000


@dataclass(slots=True)
class SaleBreakdown:
    unit_price: int
    quantity: int
    gross: int
    listing_fee: int
    sale_fee: int
    rent_share: int
    net: int
    #: net divided by gross — how much of the sticker price you keep
    take_home_rate: float
    breakeven_unit_price: int

    @property
    def summary(self) -> str:
        return (
            f"開價 {self.unit_price:,} x{self.quantity} = {self.gross:,}｜"
            f"上架費 -{self.listing_fee:,}｜成交費 -{self.sale_fee:,}｜"
            f"攤位分攤 -{self.rent_share:,}｜實收 {self.net:,}"
            f"（{self.take_home_rate * 100:.1f}%）"
        )


def sale_breakdown(
    unit_price: int,
    quantity: int = 1,
    *,
    include_rent: bool = True,
    listings_sharing_stall: int = 1,
) -> SaleBreakdown:
    """What a sale actually nets after both fees.

    ``listings_sharing_stall`` spreads the 200k rent across everything you have
    on the stall — renting for one item is a very different proposition from
    renting for sixty.
    """
    unit_price = max(MIN_UNIT_PRICE, min(MAX_UNIT_PRICE, int(unit_price)))
    quantity = max(1, int(quantity))

    gross = unit_price * quantity
    listing_fee = round(gross * LISTING_FEE_RATE)
    sale_fee = round(gross * SALE_FEE_RATE)
    rent_share = (
        round(STALL_RENT / max(1, min(listings_sharing_stall, MAX_LISTINGS)))
        if include_rent
        else 0
    )
    net = gross - listing_fee - sale_fee - rent_share

    # net(p) = p*q*(1 - 0.05 - 0.10) - rent = 0
    breakeven = round(rent_share / (quantity * (SELLER_SHARE - LISTING_FEE_RATE))) if quantity else 0

    return SaleBreakdown(
        unit_price=unit_price,
        quantity=quantity,
        gross=gross,
        listing_fee=listing_fee,
        sale_fee=sale_fee,
        rent_share=rent_share,
        net=net,
        take_home_rate=net / gross if gross else 0.0,
        breakeven_unit_price=max(MIN_UNIT_PRICE, breakeven),
    )


def ask_price_for_target(
    target_net: int,
    quantity: int = 1,
    *,
    include_rent: bool = True,
    listings_sharing_stall: int = 1,
) -> int:
    """Unit price to list at so that a sale nets ``target_net``."""
    rent_share = (
        round(STALL_RENT / max(1, min(listings_sharing_stall, MAX_LISTINGS)))
        if include_rent
        else 0
    )
    quantity = max(1, int(quantity))
    denominator = quantity * (SELLER_SHARE - LISTING_FEE_RATE)
    price = (target_net + rent_share) / denominator
    return max(MIN_UNIT_PRICE, min(MAX_UNIT_PRICE, round(price)))


def relist_loss(unit_price: int, quantity: int, attempts: int) -> int:
    """Sunk cost of listing the same item ``attempts`` times without selling.

    The listing fee is charged per attempt and never comes back, which is the
    single most expensive mistake in a stall economy.
    """
    return round(unit_price * max(1, quantity) * LISTING_FEE_RATE * max(0, attempts))
