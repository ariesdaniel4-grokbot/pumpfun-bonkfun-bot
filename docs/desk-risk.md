# Desk risk rules

RISK checks every proposed entry. RISK does not buy. These rules apply to
every bot config, including one that says `enabled: false` and is started
with `--config`. A YAML cannot turn them off.

The shipped configs are all `enabled: false`. The old sniper stays off.

## The five rules

1. **Size** is always 8% of the current wallet balance in the coin's quote
   asset. `trade.buy_amount` is not the size.
2. **Stop** is -6% from entry (`entry * 0.94`). It is recorded in
   `positions/desk-risk.json` before the buy is submitted. After the fill the
   stop is reset to -6% from the fill price.
3. **Trail** arms after +12% from entry. The distance the trailing stop sits
   below the high is `trade.trail_distance`. It ships unset (`null`). While
   it is unset, RISK refuses every entry. Do not invent a distance.
4. **Never average down.** A second buy on a coin already in the positions
   file, already bought this session, or still held in the wallet is refused.
5. **No re-entry within 30 minutes of a stop.** A stop-loss or trailing-stop
   exit writes `last_stop_at` to `positions/desk-risk.json`. The cooldown
   survives a restart. It applies to any new entry, not only the coin that
   stopped.

## Desk path and approval

Every coin moves SCOUT -> FILTER -> MEMORY -> EXECUTOR. The bot does not buy
a launch just because a listener saw it.

Before a buy, `desk/clearances.json` must name the mint with:

```json
{
  "coins": {
    "<mint>": {
      "path": ["scout", "filter", "memory"],
      "approved_by": "Aries Daniel",
      "side": "buy"
    }
  }
}
```

The path must be those three seats in that order. Approval must be exactly
`Aries Daniel`. A missing file, a skipped seat, or any other approver refuses
the entry.

The running bot does not sell on a timer, a take-profit, `manual`, or
`marry_mode`. RISK sells when the -6% stop or the armed trail is hit. Those
protective exits are the stop that was recorded before entry. A discretionary
sell still needs Aries's approval.

`pump_bot_positions sell-all` is an operator command run by hand, not the
sniper loop.

## Slippage

`buy_slippage` and `sell_slippage` stay configurable. The shipped configs
still say `0.3` (30%). A 30% sell floor can fill through a -6% stop. That
conflict is open: no new slippage cap is treated as a desk rule here.

## Trail distance

Leave `trade.trail_distance` unset until Aries names it. A value, when set,
must be a fraction in (0, 1): `0.05` means the trail sits 5% below the high.
