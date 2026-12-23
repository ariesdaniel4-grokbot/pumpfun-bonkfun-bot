"""Desk-risk fixtures for offline verifiers that still exercise a buy path.

Production refuses every entry while trail distance is unset and while
`desk/clearances.json` has no SCOUT -> FILTER -> MEMORY record and no approval
from Aries Daniel. Verifiers that are not testing those refusals arm a trail
distance and write a clearance for each mint they expect the trader to buy.
The 0.05 trail distance here is a test fixture, not a desk rule.
"""

from __future__ import annotations

import json
from pathlib import Path

from trading.desk_risk import APPROVER, DESK_PATH, DeskRisk

# Test-only trail distance so a buy path can run. Not a desk rule.
TEST_TRAIL_DISTANCE = 0.05
TEST_BALANCE = 10.0
# 8% of 10 / 0.04 = 20 tokens, the extreme_fast_token_amount many verifiers use.
TEST_PRICE = 0.04


def write_clearances(path: Path, mints: list[str], *, side: str = "buy") -> None:
    """Write SCOUT -> FILTER -> MEMORY plus Aries's approval for each mint."""
    path.parent.mkdir(parents=True, exist_ok=True)
    coins = {
        mint: {
            "path": list(DESK_PATH),
            "approved_by": APPROVER,
            "side": side,
        }
        for mint in mints
    }
    path.write_text(json.dumps({"coins": coins}, indent=2) + "\n")


def arm_trader(
    trader: object,
    mints: list[str],
    tmp: Path,
    *,
    trail_distance: float | None = TEST_TRAIL_DISTANCE,
    balance: float = TEST_BALANCE,
    price: float = TEST_PRICE,
    held_raw: int = 0,
) -> DeskRisk:
    """Let `trader` pass RISK for `mints`, with stubbed balance, price and hold."""
    clearances = tmp / "clearances.json"
    state = tmp / "desk-risk.json"
    write_clearances(clearances, mints)
    risk = DeskRisk(
        trail_distance=trail_distance,
        clearances_file=str(clearances),
        state_file=str(state),
    )
    trader.desk_risk = risk  # type: ignore[attr-defined]
    positions = getattr(trader, "positions", None)
    if positions is not None:
        positions.desk_risk = risk
        if not hasattr(positions, "stored_mints"):
            positions.stored_mints = lambda: set()
        if not hasattr(positions, "marry_mode"):
            positions.marry_mode = False
    if not hasattr(trader, "traded_mints"):
        trader.traded_mints = set()  # type: ignore[attr-defined]

    async def quote_balance(_quote: object) -> float:
        return balance

    async def entry_price(_token: object) -> float:
        return price

    async def held(_token: object) -> int:
        return held_raw

    trader._desk_quote_balance = quote_balance  # type: ignore[attr-defined]
    trader._desk_entry_price = entry_price  # type: ignore[attr-defined]
    trader._desk_held_raw = held  # type: ignore[attr-defined]
    buyer = getattr(trader, "buyer", None)
    if buyer is not None:
        if not hasattr(buyer, "amount"):
            buyer.amount = 0.0
        if not hasattr(buyer, "quote_amounts"):
            buyer.quote_amounts = {}
        if not hasattr(buyer, "extreme_fast_mode"):
            buyer.extreme_fast_mode = False
        if not hasattr(buyer, "extreme_fast_token_amount"):
            buyer.extreme_fast_token_amount = 0
    if not hasattr(trader, "quote_amounts"):
        trader.quote_amounts = {}  # type: ignore[attr-defined]
    return risk
