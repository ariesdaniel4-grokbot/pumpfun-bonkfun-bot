"""Verify the desk RISK rules cannot be bypassed by a bot config.

The sniper bought every launch it saw, at a fixed SOL amount, with no -6%
stop recorded first, no trail, no 30-minute post-stop cooldown, and no
SCOUT -> FILTER -> MEMORY path or approval from Aries Daniel.

  A. Size is 8% of the current balance.
  B. The -6% stop is entry * 0.94 and is written before a buy is submitted.
  C. Trail arms after +12%; an unset trail distance refuses entry; a set
     distance fires the trail that far below the high. The test distance is
     a fixture, not a desk rule.
  D. A second buy on a coin already held is refused.
  E. After a stop, any new entry is refused for 30 minutes, including after
     a restart that reloads the state file.
  F. A buy needs path ["scout", "filter", "memory"] and approved_by
     "Aries Daniel". A skipped seat or another approver is refused.
  G. Every shipped bots/*.yaml is enabled: false and leaves trail_distance
     unset. Config validation accepts an unset trail distance and refuses a
     value outside (0, 1).
  H. The trader buy path does not call the buyer when RISK refuses, and
     records the stop before buyer.execute when RISK allows.

Offline: no network, no wallet, no funds moved.

Usage:
    uv run tests/regression/verify_desk_risk_rules.py
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import yaml
from solders.pubkey import Pubkey

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _desk import TEST_TRAIL_DISTANCE, arm_trader, write_clearances  # noqa: E402
from _fakes import _check, _report  # noqa: E402

from config_loader import validate_config, validate_trail_distance  # noqa: E402
from core.pubkeys import WSOL_MINT  # noqa: E402
from interfaces.core import Platform, TokenInfo  # noqa: E402
from trading.base import TradeResult  # noqa: E402
from trading.desk_risk import (  # noqa: E402
    APPROVER,
    DESK_PATH,
    SIZE_FRACTION,
    STOP_COOLDOWN,
    STOP_LOSS_FRACTION,
    DeskRisk,
    size_from_balance,
    stop_price,
    trail_arm_price,
    trailing_stop_price,
)
from trading.position import ExitReason, Position  # noqa: E402
from trading.universal_trader import UniversalTrader  # noqa: E402

# Fixture trail distance for checks that need an entry allowed. Not a desk rule.
TRAIL = TEST_TRAIL_DISTANCE


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _risk(tmp: Path, *, trail: float | None = TRAIL) -> DeskRisk:
    return DeskRisk(
        trail_distance=trail,
        clearances_file=str(tmp / "clearances.json"),
        state_file=str(tmp / "state.json"),
    )


def check_a_size() -> bool:
    problems = []
    if SIZE_FRACTION != 0.08:
        problems.append(f"SIZE_FRACTION is {SIZE_FRACTION}, not 0.08")
    if size_from_balance(10.0) != 0.8:
        problems.append(f"8% of 10 is {size_from_balance(10.0)}")
    if size_from_balance(0.0) != 0.0:
        problems.append("8% of 0 is not 0")
    return _check(
        "A: size is 8% of the current balance",
        not problems,
        "; ".join(problems) or "ok",
    ) and _report(problems)


def check_b_stop() -> bool:
    problems = []
    if STOP_LOSS_FRACTION != 0.06:
        problems.append(f"STOP_LOSS_FRACTION is {STOP_LOSS_FRACTION}")
    if stop_price(1.0) != 0.94:
        problems.append(f"stop from 1.0 is {stop_price(1.0)}")
    with tempfile.TemporaryDirectory() as raw:
        tmp = Path(raw)
        risk = _risk(tmp)
        planned = risk.record_planned_entry("mint", entry_price=2.0, size=0.8)
        if planned.stop_price != 1.88:
            problems.append(f"planned stop {planned.stop_price}")
        loaded = DeskRisk(
            trail_distance=TRAIL,
            clearances_file=str(tmp / "clearances.json"),
            state_file=str(tmp / "state.json"),
        )
        again = loaded.planned_entry("mint")
        if again is None or again.stop_price != 1.88:
            problems.append(f"stop was not persisted: {again}")
        on_disk = json.loads((tmp / "state.json").read_text())
        if on_disk["planned"]["mint"]["stop_price"] != 1.88:
            problems.append(f"state file stop {on_disk}")
    return _check(
        "B: -6% stop is recorded before entry and survives a reload",
        not problems,
        "; ".join(problems) or "ok",
    ) and _report(problems)


def check_c_trail() -> bool:
    problems = []
    with tempfile.TemporaryDirectory() as raw:
        tmp = Path(raw)
        write_clearances(tmp / "clearances.json", ["mint"])
        unset = _risk(tmp, trail=None)
        reason = unset.refuse_entry("mint", held=False)
        if reason is None or "trail distance is unset" not in reason:
            problems.append(f"unset trail allowed entry: {reason}")
        risk = _risk(tmp, trail=TRAIL)
        if risk.refuse_entry("mint", held=False) is not None:
            problems.append("set trail still refused a cleared approved coin")
    entry = 1.0
    position = Position(
        mint=Pubkey.new_unique(),
        symbol="T",
        entry_price=entry,
        quantity=1.0,
        entry_time=_now(),
        stop_loss_price=stop_price(entry),
        trail_distance=TRAIL,
    )
    below_arm = trail_arm_price(entry) - 0.001
    position.update_trail(below_arm)
    if position.trail_armed:
        problems.append("trail armed before +12%")
    position.update_trail(trail_arm_price(entry))
    if not position.trail_armed:
        problems.append("trail did not arm at +12%")
    high = 1.20
    position.update_trail(high)
    trail_stop = trailing_stop_price(high, TRAIL)
    should, reason = position.should_exit(trail_stop)
    if not should or reason is not ExitReason.TRAILING_STOP:
        problems.append(f"trail did not fire at {trail_stop}: {should} {reason}")
    should, reason = position.should_exit(trail_stop + 0.0001)
    if should:
        problems.append(f"trail fired above the trail stop: {reason}")
    return _check(
        "C: trail arms after +12%; unset distance refuses entry",
        not problems,
        "; ".join(problems) or "ok",
    ) and _report(problems)


def check_d_no_average_down() -> bool:
    problems = []
    with tempfile.TemporaryDirectory() as raw:
        tmp = Path(raw)
        write_clearances(tmp / "clearances.json", ["mint"])
        risk = _risk(tmp)
        reason = risk.refuse_entry("mint", held=True)
        if reason is None or "average down" not in reason:
            problems.append(f"held coin was not refused: {reason}")
        if risk.refuse_entry("mint", held=False) is not None:
            problems.append("flat coin was refused")
    return _check(
        "D: never average down",
        not problems,
        "; ".join(problems) or "ok",
    ) and _report(problems)


def check_e_cooldown() -> bool:
    problems = []
    with tempfile.TemporaryDirectory() as raw:
        tmp = Path(raw)
        write_clearances(tmp / "clearances.json", ["mint"])
        risk = _risk(tmp)
        stopped = _now()
        risk.record_stop(stopped)
        reason = risk.refuse_entry(
            "mint", held=False, now=stopped + timedelta(minutes=29)
        )
        if reason is None or "30 minutes" not in reason:
            problems.append(f"cooldown did not refuse: {reason}")
        later = risk.refuse_entry(
            "mint", held=False, now=stopped + STOP_COOLDOWN + timedelta(seconds=1)
        )
        if later is not None:
            problems.append(f"entry still refused after 30 minutes: {later}")
        reloaded = DeskRisk(
            trail_distance=TRAIL,
            clearances_file=str(tmp / "clearances.json"),
            state_file=str(tmp / "state.json"),
        )
        persisted = reloaded.refuse_entry(
            "mint", held=False, now=stopped + timedelta(minutes=5)
        )
        if persisted is None:
            problems.append("cooldown did not survive a reload")
    return _check(
        "E: 30-minute post-stop cooldown persists across restarts",
        not problems,
        "; ".join(problems) or "ok",
    ) and _report(problems)


def check_f_path_and_approval() -> bool:
    problems = []
    with tempfile.TemporaryDirectory() as raw:
        tmp = Path(raw)
        risk = _risk(tmp)
        if risk.refuse_entry("mint", held=False) is None:
            problems.append("missing clearance allowed entry")
        write_clearances(tmp / "clearances.json", ["mint"])
        path = tmp / "clearances.json"
        data = json.loads(path.read_text())
        data["coins"]["mint"]["path"] = ["scout", "memory"]
        path.write_text(json.dumps(data))
        skipped = _risk(tmp).refuse_entry("mint", held=False)
        if skipped is None or "SCOUT" not in skipped:
            problems.append(f"skipped FILTER was allowed: {skipped}")
        data["coins"]["mint"]["path"] = list(DESK_PATH)
        data["coins"]["mint"]["approved_by"] = "someone else"
        path.write_text(json.dumps(data))
        other = _risk(tmp).refuse_entry("mint", held=False)
        if other is None or APPROVER not in other:
            problems.append(f"wrong approver was allowed: {other}")
        data["coins"]["mint"]["approved_by"] = APPROVER
        path.write_text(json.dumps(data))
        if _risk(tmp).refuse_entry("mint", held=False) is not None:
            problems.append("cleared approved coin was refused")
        sell = _risk(tmp).refuse_discretionary_sell("mint")
        if sell is None:
            problems.append("buy approval was treated as a sell approval")
    return _check(
        "F: SCOUT -> FILTER -> MEMORY and Aries Daniel approval are required",
        not problems,
        "; ".join(problems) or "ok",
    ) and _report(problems)


def check_g_shipped_configs() -> bool:
    problems = []
    for path in sorted((PROJECT_ROOT / "bots").glob("*.yaml")):
        cfg = yaml.safe_load(path.read_text()) or {}
        if cfg.get("enabled") is not False:
            problems.append(f"{path.name}: enabled is {cfg.get('enabled')!r}")
        trade = cfg.get("trade") or {}
        if trade.get("trail_distance") is not None:
            problems.append(
                f"{path.name}: trail_distance is {trade.get('trail_distance')!r}"
            )
        try:
            validate_trail_distance(cfg)
        except ValueError as e:
            problems.append(f"{path.name}: {e}")
    try:
        validate_trail_distance({"trade": {"trail_distance": 0.0}})
        problems.append("trail_distance 0 was accepted")
    except ValueError:
        pass
    try:
        validate_trail_distance({"trade": {"trail_distance": 1.0}})
        problems.append("trail_distance 1 was accepted")
    except ValueError:
        pass
    sample = yaml.safe_load(
        (PROJECT_ROOT / "bots" / "bot-sniper-2-logs.yaml").read_text()
    )
    sample["private_key"] = "1" * 64
    sample["rpc_endpoint"] = "https://rpc.example"
    sample["wss_endpoint"] = "wss://rpc.example"
    try:
        validate_config(sample)
    except Exception as e:  # noqa: BLE001
        # private_key may fail later wallet decode; trail must not be the cause
        if "trail_distance" in str(e):
            problems.append(f"shipped logs config failed trail validation: {e}")
    return _check(
        "G: every shipped config is disabled and leaves trail distance unset",
        not problems,
        "; ".join(problems) or "ok",
    ) and _report(problems)


def _stub_trader(events: list[str]) -> UniversalTrader:
    trader = object.__new__(UniversalTrader)
    trader.min_wallet_balance = None
    trader.platform = Platform.PUMP_FUN
    trader.extreme_fast_mode = False
    trader.yolo_mode = False
    trader.quote_amounts = {WSOL_MINT: 0.01}
    trader.traded_mints = set()
    trader._below_min_balance = False
    trader._has_chain_checks = False
    trader.block0 = "pay"
    trader.wait_time_after_creation = 0

    async def no_skip(_token: TokenInfo) -> None:
        return None

    trader.intake = SimpleNamespace(skip_reason=no_skip, entry="new_launch")

    async def execute(_token: TokenInfo) -> TradeResult:
        events.append("buy")
        planned = trader.desk_risk.planned_entry(str(_token.mint))
        events.append("stop-on-disk" if planned is not None else "no-stop")
        return TradeResult(success=False, error_message="stub")

    async def nothing(*_a: object, **_k: object) -> None:
        return None

    trader.buyer = SimpleNamespace(
        execute=execute,
        amount=0.01,
        quote_amounts={WSOL_MINT: 0.01},
        extreme_fast_mode=False,
        extreme_fast_token_amount=20,
    )
    trader._handle_failed_buy = nothing  # noqa: SLF001
    trader.positions = SimpleNamespace(
        wait_for_free_slot=nothing,
        stored_mints=lambda: set(),
        marry_mode=False,
    )
    trader._check_balance = lambda: None  # noqa: SLF001
    return trader


def _coin() -> TokenInfo:
    return TokenInfo(
        name="C",
        symbol="C",
        uri="",
        mint=Pubkey.new_unique(),
        platform=Platform.PUMP_FUN,
        quote_mint=WSOL_MINT,
    )


async def _check_h() -> list[str]:
    problems = []
    with tempfile.TemporaryDirectory() as raw:
        tmp = Path(raw)
        coin = _coin()
        events: list[str] = []
        trader = _stub_trader(events)
        trader.desk_risk = DeskRisk(
            trail_distance=None,
            clearances_file=str(tmp / "missing.json"),
            state_file=str(tmp / "state.json"),
        )
        await trader._handle_token(coin)  # noqa: SLF001
        if events:
            problems.append(f"unset trail still bought: {events}")

        events.clear()
        trader = _stub_trader(events)
        arm_trader(trader, [str(coin.mint)], tmp)
        await trader._handle_token(coin)  # noqa: SLF001
        if events != ["buy", "stop-on-disk"]:
            problems.append(f"approved path events {events}")
        if trader.buyer.amount != size_from_balance(10.0):
            problems.append(f"buyer size {trader.buyer.amount}, not 8% of 10")

        events.clear()
        held_trader = _stub_trader(events)
        arm_trader(held_trader, [str(coin.mint)], tmp, held_raw=5)
        await held_trader._handle_token(coin)  # noqa: SLF001
        if events:
            problems.append(f"held coin was bought again: {events}")
    return problems


def check_h_trader_path() -> bool:
    problems = asyncio.run(_check_h())
    return _check(
        "H: trader refuses without RISK and records the stop before the buy",
        not problems,
        "; ".join(problems) or "ok",
    ) and _report(problems)


def main() -> int:
    results = [
        check_a_size(),
        check_b_stop(),
        check_c_trail(),
        check_d_no_average_down(),
        check_e_cooldown(),
        check_f_path_and_approval(),
        check_g_shipped_configs(),
        check_h_trader_path(),
    ]
    print("PASS" if all(results) else "FAIL")
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
