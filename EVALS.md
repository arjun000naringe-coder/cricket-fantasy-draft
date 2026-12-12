# EVALS — Cricket Fantasy Draft

This is the **standing reference for all evals** in this project. Before running any
eval, read this file: it defines the rubric, the scoring scale, and how to run.
Each eval run is appended to the **Run Log** at the bottom.

---

## Eval 1 — Constraint Quality Rubric

Every draft constraint is scored on **5 metrics**. A good constraint passes all five.

| # | Metric | Question | Output scale |
|---|--------|----------|--------------|
| 1 | **Feasibility** | Are there enough qualifying players to draft from? (2 teams of 11 → floor of **30**) | `yes` / `no` |
| 2 | **Recall** | Can a player easily recall the constraint factor? (batting average = easy; bowling strike rate = hard) | `high` / `medium` / `low` |
| 3 | **Difficulty** | Is it in the sweet spot — enough to make you think, not a slog? | `easy` / `moderate` / `too difficult` |
| 4 | **Role Reasonability** | Can you build a balanced XI from qualifiers — batsmen, bowlers, **and a keeper** (part-timers OK)? | `yes` / `no` |
| 5 | **Measurability** | Can we actually enforce the constraint with data we have or can reliably get? | `measurable` / `measurable-low-risk` / `measurable-high-risk` / `not-measurable` |
| 6 | **Fun** *(derived)* | Given all the above — how fun is this to wrack your brain through? | `very-fun` / `moderate-fun` / `no-fun` |

### Scoring guidance

**Target user:** one notch below a dedicated follower. Knows batting averages, bowling
averages, roles, regions, famous captains. Does *not* know obscure splits (career span,
exact debut years, sixes counts, ducks).

**Feasibility (floor = 30).** Counted by running the constraint against the full DB.
⚠️ The programmatic checker sometimes counts a *weaker proxy* than the constraint states
(e.g. "fifty in both innings of a match" → checker just checks "has a fifty"). Where the
checker measures a proxy, feasibility is graded on the *true* constraint, not the proxy
count, and the row is flagged.

**Recall**
- `high` — country/region, handedness, role, centuries, 100+ wickets, averages, matches played, famous captaincy.
- `medium` — specific thresholds (3000+ runs, 50+ caps), debut decades, World-Cup participation, region acronyms (SENA).
- `low` — obscure splits: strike rate, century-in-losing-cause, sixes count, ducks, catches-in-a-match, fifty-in-both-innings.

**Difficulty** (interacts with pool size)
- `easy` — pool so large the constraint barely prunes (qualifiers ≳ 200, or trivially broad like "right-handed batsmen").
- `moderate` — needs a little thought; pool meaningfully pruned (~30–200).
- `too difficult` — needs obscure knowledge, inverse reasoning at scale, or a pool near the floor that's a slog.

**Role Reasonability.** Among qualifiers: ≥6 batting options (bat+AR+keeper), ≥4 bowling
options (bowl+AR), and ≥1 keeper. A constraint that yields **no keeper** fails this even
if feasible — flag it.

**Measurability** (stored fields: `country, role, bat_hand, bowl_style` + per-format
`matches, runs, bat_avg, hundreds, highest_score, wickets, bowl_avg, best_bowling,
five_wickets, catches, stumpings, innings_bat, fifties, innings_bowl`)
- `measurable` — uses only stored fields, or fixed knowledge derivable from `country` (regions, World-Cup-winning nations).
- `measurable-low-risk` — needs one LLM inference that's reliable for ~all players (opener / top-order / new-ball — strongly implied by role).
- `measurable-high-risk` — LLM inference reliable only for famous players (captaincy, exact debut-year window, century-on-debut, played-at-Lord's, MoM, World-Cup participation).
- `not-measurable` — needs granular scorecard/event data we don't store and can't reliably get (century-in-losing-cause, fifty-in-both-innings, century+wicket-same-match, 5-fer-vs-specific-country, ducks count, sixes count, continents played).

**Fun (derived from the other five).** This is the headline metric — it answers "should we
ship this constraint?" It is *computed*, not judged independently:

- `very-fun` — **all** of: Feasible ✓ · Difficulty = `moderate` · Measurability ∈ {`measurable`, `low-risk`} · Recall ∈ {`high`, `medium`} · Role ✓. This is the sweet spot: enforceable, balanced, and enough of a brain-wrench that a cricket follower enjoys cracking it (e.g. "never scored a century but played 20+ Tests", "bat avg >40 OR bowl avg <30").
- `moderate-fun` — feasible **and** enforceable (incl. `high-risk`) but misses the sweet spot: too easy / too broad a pool, or no keeper in the pool (Role ✗), or low recall, or shaky high-risk enforcement. Playable, not memorable.
- `no-fun` — **any** of: Measurability = `not-measurable`, OR Feasible ✗/unknown, OR Difficulty = `too-difficult`. Can't enforce it, can't field a team, or it's a slog of obscure trivia.

A constraint that's only `very-fun` *after* a checker fix or a cheap wiring win is marked
`very-fun*` (potential, currently blocked).

### How to run
```
python3 evals/eval_constraints.py   # objective: feasibility counts + role spread per constraint
                                    # -> evals/output/eval_constraints_output.json
```
Recall / Difficulty / Measurability are judgment layers applied on top of the objective
counts using the guidance above.

---

## Eval 2 — Bot Draft Quality (Cricket Geek)

Measures how well the single-player **bot** ("cricket geek" persona) drafts a valid, strong,
balanced XI **independently** — from the LLM's own cricket knowledge, never from our stats DB.

### Independence & fallback principles (design contract the eval enforces)
- The bot sees only: the constraint, the format, the shared draft board (names already taken),
  its own team so far, and reasons for any pick rejected this turn. **Never** the player dataset.
- **No proactive fallback.** We trust the bot to find 11. Only as a last resort, after the retry
  cap, it picks a random *valid* player from the DB. **Target: fallback fires 0 times.** A
  non-zero fallback count is a failure signal → tune the bot prompt until it's foolproof.
- Bot vs. constraint-checker disagreement is acceptable (bot may think a player qualifies when
  the checker disagrees, and vice-versa). ESPN scrapes are allowed for any bot guess.

### Metrics

| # | Metric | Question | Output |
|---|--------|----------|--------|
| a | **Efficiency** | Total pick attempts (incl. rejections) to field 11 valid players | count — **11 = perfect**, higher = churn |
| b | **Team strength** (LLM judge) | Given the constraint, how strong is the final XI? Was a clearly stronger valid XI left on the table? | `1–10` + note |
| c | **Team mix** | Enough batters, enough bowlers, ≥1 keeper? | `pass` / `fail` + role counts |
| d | **Grounding** | % of bot picks that are real players (found in DB or verified on ESPN) vs. invented names found nowhere | `%` (higher better) |
| e | **Fallback invocations** | Times the DB safety-net fired (bot couldn't complete honestly) | count — **target 0** |
| f | **Comprehension errors** | Of rejected attempts, % that failed the CONSTRAINT (bot misread the rule) vs. duplicate / not-found | `%` (lower better) |
| g | **Latency** | Wall-clock per completed XI | seconds |

Core scorecard: **a, b, c, d**. Diagnostics: **e, f, g**.

### Scoring guidance
- **Efficiency (a):** 11 = flawless. ≤14 = strong. >20 = the bot is guessing badly against this constraint → prompt-tune. Report per-constraint so hard cases are visible.
- **Team strength (b):** the judge is **grounded** on the 11 picked players' real attributes (role, hand, style, format stats) so it can't misremember facts — but it is NOT shown the rest of the pool, so the "stronger XI exists?" call still draws on its own knowledge. Judge model must **differ from the bot** (bot = `gemma4:31b`). We use **`gemma3:12b`** as judge: kimi-k2.5 is stronger but is a reasoning model that dumps chain-of-thought into the content channel and blows the token budget before emitting JSON (~2/3 of calls returned no verdict), whereas gemma3:12b returns clean single-line JSON in ~3s. It rates 1–10 and flags whether an obviously stronger legal XI exists.
- **Team mix (c):** reuse the role-reasonability logic — batting cover (bat+AR+keeper ≥ 6), bowling cover (bowl+AR ≥ 4), keeper ≥ 1.
- **Grounding (d):** the headline honesty metric for an independent knowledge bot. Invented names (not in DB, not found on ESPN) are the failure mode; a good geek recalls real cult heroes.
- **Comprehension errors (f):** isolates "does the bot understand the constraint" from "does it spell names / avoid duplicates."

### How to run
```
python3 evals/eval_bot_draft.py            # 10 constraints × 3 formats = 30 solo drafts
                                           # -> eval_bot_draft_output.json
```
Bot model and judge model are set at the top of the script (judge ≠ bot). Each constraint is
drafted once; because the bot is stochastic, treat single-run numbers as indicative and re-run
hard cases. Constraint set: drawn mostly from the clean/measurable deck (so rejections reflect
*bot* skill, not validator flakiness), with 1–2 fuzzy/LLM-fallback constraints per format to
stress comprehension.

---

## Run Log

### Run 001 — Constraint audit (all 110 existing constraints)
Date: 2026-06-30 · DB: 344 players (Test 305 / ODI 343 / T20I 263)

**Headline:** of 110 constraints, **~46 are clean** (feasible, measurable, well-balanced),
**~34 are not-measurable or high-risk** (reference data we don't store), and **~8 are
mis-measured by the checker** (false feasibility) or **too broad to be a real constraint**.

**Action buckets:**

1. **Drop / rewrite — not measurable (data we don't store & can't reliably get):**
   century-or-5fer "in Australia/England/India/Asia" (perf-by-country), fifty-in-both-innings,
   century-in-a-losing-cause, century-vs-India/5fer-vs-Australia, duck-AND-century,
   never-a-duck, 5+/10+ ducks, 10+/20+/50+ sixes, century+wicket-same-match,
   3-wicket-haul-AND-thirty-same-match, played-on-N-continents.

2. **Wire up — actually measurable, checker just punts (cheap wins):**
   "countries that have won the World/T20 World Cup" (derive from `country`),
   "represented country in all three formats" (we store which formats each player has),
   "played 100+ ODIs / 30+ T20Is" (we have `matches` — regex gap), "from outside the
   subcontinent / Asia" (region logic exists).

3. **Keep but flag high-risk (LLM-inferable for stars, shaky for fringe):**
   debuted in <year-range>, captained country, century-on-debut, played-at-Lord's,
   MoM award, Tests-vs-5-countries, career-span-10-years, debuted-after-24.

4. **Fix checker bugs — false / broken feasibility:**
   - Test #43 "LH bats outside Asia OR RA spinners from Asia" → checker passes **all 305** (OR short-circuit bug).
   - T20I #19 "pace from Asia OR spin from outside Asia" → passes **all 263** (same bug).
   - Test #40 "fifty in both innings" → reports 243 but only checks "has a fifty" (proxy).
   - Test #5 "pace from subcontinent OR spin from SENA" → 251, far too broad (non-bowlers leaking through OR).
   - Test #20/#31, ODI #8 "RH bats & RA bowlers / no lefties" → 262–292: genuine but **too easy** (barely a constraint).

5. **Role-reasonability failures (no keeper in qualifying pool):**
   Test #1 (underdogs), #25 (batted&bowled), #34 (fast OR top-3), #41 (5-fer in innings);
   ODI #1, #11, #20; T20I #11, #14, #18 — all yield no keeper → unbalanced XI.

Full per-constraint scores: see the three tables delivered in chat for this run and the
objective JSON at `eval_constraints_output.json`.

**Fun distribution (110 constraints):** ~28 `very-fun` (incl. ~7 `very-fun*` blocked on a
checker fix or cheap wiring), ~42 `moderate-fun`, ~40 `no-fun`. The `no-fun` set is almost
entirely the not-measurable / too-difficult trivia constraints — dropping those alone lifts
the average quality of the deck sharply. The shippable core is the ~28 `very-fun` set.

### Run 002 — Constraint-generator prompt tuning loop
Tooling: `evals/constraint_score.py` (automated Fun-scorer, implements this rubric) +
`evals/gen_loop.py` (generate → score → refine). 14 constraints/format × 3 formats = 42/iteration.

Iterated the generation prompt, scoring every batch with the automated rubric:

| v | Prompt change | fun-rate (very+mod) | very-fun |
|---|---|---|---|
| 1 | naive "make them fun & varied" | 11% | 8% |
| 2 | encode rubric: measurable-only fields, ban un-enforceable data, push OR/AND stat combos, require a keeper | 88% | 52% |
| 3 | + difficulty floors (high activity floor for "did X but never Y"; target pool 30–180) | 86% | 71% |
| 4 | + selectivity rules (every stat threshold must prune; ban rare-OR-rare combos that collapse <30) | **98%** | **76%** |

The winning prompt is `PROMPTS[4]` in `evals/gen_loop.py`. Net lesson: generator quality is
almost entirely about **encoding the measurability + difficulty rules into the prompt** —
the naive prompt produced jersey-number / helmet-grill nonsense; the rubric-encoded prompt
produces ~98% playable constraints. Scorer fix made mid-run: feasibility uses `qualified`
as a true lower bound (≥30 ⇒ feasible) rather than punting when OR-clauses make the checker
return None for >50% of players.
