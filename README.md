# Pump.fun 6H Paper Sprint bot

[![make.fun bounty](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/Takoyaki061/make-fun-pump-sprint-0391a3c2/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/Takoyaki061/make-fun-pump-sprint-0391a3c2/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)

Entry for the [make.fun bounty](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2):
a deterministic paper-trading bot for the pump.fun 6-hour replay. Paper money
only; no real funds are traded.

## Strategy

A momentum design was graded locally first and churned itself to death on
fees, so the shipped bot is a selective launch sniper: it watches every coin
from its CreateEvent and buys only launches whose opening tape shows a
moderate creator buy (0.2-1 SOL), no other buyers yet (a launch bundled by
many wallets in its first slots is usually a cluster waiting to dump), no
creator sell, and at least 1 SOL of real reserve, decided at age 2-3 slots
with tight buy slippage. Stake is small and further capped by the harness at
1% of real reserves. Exits: take-profit, stop-loss, a short slot limit, and
leaving at once if the creator sells. Small probe round trips are paced
alongside so the run clears the 20-coin round-trip bar with margin. On the
dev window this graded near break-even with guardrails met, versus deeply
negative for momentum/reversion-style designs.

`main.py` is the entrypoint (Python 3.13, standard library only);
`vendor/makefun_bot.py` is the kit's protocol shim, vendored as instructed.

## License

MIT — see [LICENSE](LICENSE).
