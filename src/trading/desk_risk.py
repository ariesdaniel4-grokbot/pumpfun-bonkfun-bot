"""Desk risk rules for every bot config.

RISK checks a proposed entry and never buys. Size, stop, trail arming, no
averaging down, the post-stop cooldown, the SCOUT -> FILTER -> MEMORY path
and Aries Daniel's approval are enforced here so a YAML cannot turn them off.

The trail distance below the high is unset until Aries names it. An unset
distance refuses every entry.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from utils.logger import get_logger

logger = get_logger(__name__)

#: Fraction of the current quote balance spent on each entry.
SIZE_FRACTION = 0.08
#: Stop sits this far below entry (entry * 0.94).
STOP_LOSS_FRACTION = 0.06
#: Trailing arms once price is this far above entry.
TRAIL_ARM_FRACTION = 0.12
#: No new entry for this long after a stop.
STOP_COOLDOWN = timedelta(minutes=30)
#: Seats a coin must clear, in order, before EXECUTOR may buy.
DESK_PATH = ("scout", "filter", "memory")
#: Buys and discretionary sells need this approval.
APPROVER = "Aries Daniel"

DEFAULT_CLEARANCES_FILE = "desk/clearances.json"
DEFAULT_STATE_FILE = "positions/desk-risk.json"


def size_from_balance(balance: float) -> float:
    """Entry size: 8% of `balance`, in the same units as `balance`."""
    return SIZE_FRACTION * balance


def stop_price(entry_price: float) -> float:
    """The -6% stop recorded from `entry_price`."""
    return entry_price * (1.0 - STOP_LOSS_FRACTION)


def trail_arm_price(entry_price: float) -> float:
    """Price at which trailing starts: +12% from entry."""
    return entry_price * (1.0 + TRAIL_ARM_FRACTION)


def trailing_stop_price(high_water: float, trail_distance: float) -> float:
    """Trail stop: `trail_distance` below the high, as a fraction of the high."""
    return high_water * (1.0 - trail_distance)


def _utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _parse_time(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        return parsed.astimezone(UTC).replace(tzinfo=None)
    return parsed


def _atomic_write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    tmp.replace(path)


def trail_distance_error(value: object) -> str | None:
    """Why `trade.trail_distance` cannot be used, or None when it is unset or valid.

    Unset (`None`) is allowed: entries are refused until Aries names a distance.
    """
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "trade.trail_distance must be a fraction in (0, 1), or null"
    if not math.isfinite(value) or not (0.0 < float(value) < 1.0):
        return "trade.trail_distance must be a fraction in (0, 1), or null"
    return None


@dataclass(frozen=True)
class PlannedEntry:
    """Stop and size recorded before the buy is submitted."""

    mint: str
    entry_price: float
    stop_price: float
    size: float
    recorded_at: datetime


class DeskRisk:
    """RISK seat: entry checks, planned stops, trail settings, stop cooldown."""

    def __init__(
        self,
        *,
        trail_distance: float | None = None,
        clearances_file: str | None = DEFAULT_CLEARANCES_FILE,
        state_file: str | None = DEFAULT_STATE_FILE,
    ) -> None:
        error = trail_distance_error(trail_distance)
        if error:
            raise ValueError(error)
        self.trail_distance = None if trail_distance is None else float(trail_distance)
        self.clearances_file = Path(clearances_file) if clearances_file else None
        self.state_file = Path(state_file) if state_file else None
        self._state: dict[str, Any] = {"planned": {}, "trails": {}}
        self._load_state()

    def _load_state(self) -> None:
        path = self.state_file
        if path is None or not path.exists():
            return
        try:
            loaded = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError) as e:
            logger.warning(f"Could not read desk risk state {path}: {e}")
            return
        if isinstance(loaded, dict):
            planned = loaded.get("planned")
            trails = loaded.get("trails")
            self._state = {
                "last_stop_at": loaded.get("last_stop_at"),
                "planned": planned if isinstance(planned, dict) else {},
                "trails": trails if isinstance(trails, dict) else {},
            }

    def _save_state(self) -> None:
        if self.state_file is None:
            return
        _atomic_write(self.state_file, self._state)

    def last_stop_at(self) -> datetime | None:
        """When the last stop or trailing stop fired; None if none is recorded."""
        return _parse_time(self._state.get("last_stop_at"))

    def record_stop(self, when: datetime | None = None) -> None:
        """Persist that a stop fired, starting the 30-minute cooldown."""
        stamped = when or _utc_now()
        self._state["last_stop_at"] = stamped.isoformat()
        self._save_state()

    def cooldown_reason(self, now: datetime | None = None) -> str | None:
        """Why a new entry is refused by the post-stop cooldown, or None."""
        last = self.last_stop_at()
        if last is None:
            return None
        current = now or _utc_now()
        elapsed = current - last
        if elapsed < STOP_COOLDOWN:
            remain = STOP_COOLDOWN - elapsed
            minutes = max(1, int(remain.total_seconds() // 60) or 1)
            return (
                f"a stop fired at {last.isoformat()}; no new entry for 30 minutes "
                f"({minutes} min left)"
            )
        return None

    def record_planned_entry(
        self,
        mint: str,
        *,
        entry_price: float,
        size: float,
        when: datetime | None = None,
    ) -> PlannedEntry:
        """Record the -6% stop from `entry_price` before the buy is submitted.

        Raises:
            ValueError: `entry_price` or `size` is not a positive finite number
        """
        if (
            not math.isfinite(entry_price)
            or entry_price <= 0
            or not math.isfinite(size)
            or size <= 0
        ):
            raise ValueError("planned entry needs a positive price and size")  # noqa: TRY003
        planned = PlannedEntry(
            mint=mint,
            entry_price=entry_price,
            stop_price=stop_price(entry_price),
            size=size,
            recorded_at=when or _utc_now(),
        )
        planned_map = self._state.setdefault("planned", {})
        planned_map[mint] = {
            "entry_price": planned.entry_price,
            "stop_price": planned.stop_price,
            "size": planned.size,
            "recorded_at": planned.recorded_at.isoformat(),
        }
        self._save_state()
        return planned

    def planned_entry(self, mint: str) -> PlannedEntry | None:
        """The stop recorded for `mint` before its buy, if one is on disk."""
        raw = (self._state.get("planned") or {}).get(mint)
        if not isinstance(raw, dict):
            return None
        try:
            entry_price = float(raw["entry_price"])
            recorded_stop = float(raw["stop_price"])
            size = float(raw["size"])
        except (KeyError, TypeError, ValueError):
            return None
        recorded_at = _parse_time(raw.get("recorded_at")) or _utc_now()
        return PlannedEntry(
            mint=mint,
            entry_price=entry_price,
            stop_price=recorded_stop,
            size=size,
            recorded_at=recorded_at,
        )

    def clear_planned_entry(self, mint: str) -> None:
        planned_map = self._state.setdefault("planned", {})
        if mint in planned_map:
            del planned_map[mint]
            self._save_state()

    def save_trail(
        self,
        mint: str,
        *,
        high_water: float,
        armed: bool,
    ) -> None:
        trails = self._state.setdefault("trails", {})
        trails[mint] = {"high_water": high_water, "armed": armed}
        self._save_state()

    def load_trail(self, mint: str) -> tuple[float | None, bool]:
        raw = (self._state.get("trails") or {}).get(mint)
        if not isinstance(raw, dict):
            return None, False
        high = raw.get("high_water")
        high_water = float(high) if isinstance(high, (int, float)) else None
        return high_water, bool(raw.get("armed"))

    def clear_trail(self, mint: str) -> None:
        trails = self._state.setdefault("trails", {})
        if mint in trails:
            del trails[mint]
            self._save_state()

    def _clearances(self) -> dict[str, Any]:
        path = self.clearances_file
        if path is None or not path.exists():
            return {}
        try:
            loaded = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError) as e:
            logger.warning(f"Could not read desk clearances {path}: {e}")
            return {}
        if not isinstance(loaded, dict):
            return {}
        coins = loaded.get("coins", loaded)
        return coins if isinstance(coins, dict) else {}

    def coin_record(self, mint: str) -> dict[str, Any] | None:
        record = self._clearances().get(mint)
        return record if isinstance(record, dict) else None

    def path_reason(self, mint: str) -> str | None:
        """Why the coin has not cleared SCOUT -> FILTER -> MEMORY, or None."""
        record = self.coin_record(mint)
        if record is None:
            return (
                "no desk path record: the coin must clear SCOUT, FILTER and "
                "MEMORY in that order"
            )
        path = record.get("path")
        if path != list(DESK_PATH):
            return (
                "desk path is incomplete or out of order: every coin moves "
                "SCOUT -> FILTER -> MEMORY -> EXECUTOR"
            )
        return None

    def approval_reason(self, mint: str, *, side: str) -> str | None:
        """Why Aries has not approved this buy or sell, or None."""
        record = self.coin_record(mint)
        if record is None:
            return f"no approval from {APPROVER} for this {side}"
        if record.get("approved_by") != APPROVER:
            return f"{side} needs explicit approval from {APPROVER}"
        approved_side = record.get("side", "buy")
        if approved_side != side:
            return f"{APPROVER}'s approval is for {approved_side}, not this {side}"
        return None

    def refuse_entry(
        self,
        mint: str,
        *,
        held: bool,
        marry_mode: bool = False,
        now: datetime | None = None,
    ) -> str | None:
        """Why RISK refuses this entry, or None when the entry rules pass.

        Balance, size, a readable price and a recorded stop are checked by the
        caller once this returns None: they need a chain read.
        """
        if self.trail_distance is None:
            return (
                "trail distance is unset; Aries has not named how far below "
                "the high the trailing stop sits, so no entry is allowed"
            )
        if marry_mode:
            return "marry_mode never sells, so the -6% stop cannot be enforced"
        if held:
            return "already holding this coin; never average down"
        cooldown = self.cooldown_reason(now)
        if cooldown:
            return cooldown
        path = self.path_reason(mint)
        if path:
            return path
        return self.approval_reason(mint, side="buy")

    def refuse_discretionary_sell(self, mint: str) -> str | None:
        """Why a sell that is not a stop or trail needs Aries's approval."""
        return self.approval_reason(mint, side="sell")
