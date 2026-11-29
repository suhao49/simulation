# Codex stress run: 3 villages run separately, 1376–1385, `stress` scenario

Produced at commit `7319ed1` on the user's machine (Windows, Python 3.15) with
`drive --backend codex --model gpt-6-luna --parallel 8 --extra=--json`. All roles played by
`gpt-6-luna`: the lord, the reeve and the 16 most salient households each quarter; the other
households used code policies. Seeds 21, 22 and 23; the three runs ran at the same time.
Decision logs: [runs/codex_stress/](../runs/codex_stress/). They replay identically only at `7319ed1`:
the food-measure fix that followed changes the code policies, so the simulation diverges at HEAD.

## Usage

| | Total | Per call |
|---|---|---|
| Calls | 2,160 (lord 120, reeve 120, peasants 1,920) | |
| Failed calls | 0 | |
| Input tokens | 34.3M | 15,875 |
| of which cached | 24.6M (72%) | 11,407 |
| Output tokens | 147k (reasoning 43k) | 68 (reasoning 20) |
| Time per call | | 9.7 s mean, 21.5 s max |
| Wall time | about 25 min per run, 3 runs at once | about 86 calls/min overall |

Prompts average about 650 tokens (2,600 characters / 4). The other ~15,200 input tokens per call are
the Codex CLI's own agent instructions, sent on every call.

## Fallbacks

7 of 120 lord decisions (5.8%) fell back to the code policy, all for the same reason: the lord combined
real actions with "Change nothing this quarter", meaning "leave rents and services unchanged". In 4 of
the 7 the code policy's substitute reversed the model's choice. Fixed after this run: "no action" is now
dropped when other actions come with it, the option reads "Take no action at all this quarter (choose
this only on its own)", and the lord prompt says rents and services stay as they are unless changed.

## Behaviour: model vs code policy on the same seeds (mean of 3)

| | Model | Code policy |
|---|---|---|
| Rent / labour service at the end | 0.9 / 0 days | 1.25 / 2 days |
| Rulings for tenant / for lord | 155 / 5 | 106 / 107 |
| Concessions / appeals to the Crown | 15 / 9 | 0 / 0 |
| Fines | 29 | 106 |
| Lord's coin at the end | 17,222d | 24,636d (model about 30% lower) |
| Mean unrest | 0.082 | 0.165 |
| Failed musters | 1 | 31 |
| Risings | 0 | 0 |

- Reeve: reported truthfully 94/120 times, played troubles down 26/120.
- Peasants: `WORK` in 1,703 of 1,920 decisions (89%).
- The code-policy column was computed with the old food measure (see below).

## Food measure (fixed after this run)

"Months of food" counted stored grain only. 853 peasant decisions showed under 1.5 months; 730 of those
households held over 200d in coin, mostly cottars and landless households living on wages. The code
policy borrowed on that figure (177 `BORROW` in seed 23 alone). Food security is now grain plus what the
household's coin buys at the current price; lending, gifts and theft still use grain alone. Phase 1 was
re-run (see the README).
