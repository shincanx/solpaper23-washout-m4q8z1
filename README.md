# Two-Tier Washout Buyer

[![make.fun](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333/shincanx/solpaper23-washout-m4q8z1/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-fa2d5333/shincanx/solpaper23-washout-m4q8z1/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333)

Deterministic paper-trading bot for the make.fun bounty
[Solana 1H Bar Paper Sprint](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-fa2d5333)
(`bars-replay/v1`, seven Solana assets, 10,000 USDC paper capital).

## Strategy

Cash most of the time; buy only broad washouts. An asset qualifies when it
sits at least 3% below its 49-bar high, its trailing 12-bar return is at
most -3.5%, at least four of the seven assets are simultaneously dipping,
and the latest hour has stabilised (return no worse than -0.8%). The four
deepest qualifiers are bought at just under the 25% per-asset weight cap.

Exits are two-tier: shallow dips take profit at +3%, deep dips (9% or more)
at +7% with a trailing exit armed at a +5.5% peak. Both tiers share a -9%
stop, a 44-hour maximum hold, a 26-hour laggard exit, and a three-bar
cooldown after any sale. If bar 58 arrives with fewer than eight orders
sent and a flat book, a small short-lived momentum rescue basket satisfies
the minimum-trade guardrail at bounded risk.

Standard library only, no clock, no randomness, no network: the same bars
always produce byte-identical orders. `vendor/makefun_bars.py` is the
make.fun bars-replay SDK speaking the stdin/stdout JSON protocol;
`main.py` contains only the strategy.

## License

MIT, see [LICENSE](LICENSE).
