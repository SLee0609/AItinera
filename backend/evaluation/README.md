# Evaluation

A controlled comparison of AItinera's day planning against two baselines. For each trip, all three
planners get **the same verified stops**, and their plans are scored with **the same Google Routes
transit times**. The only difference is how stops are split into days and ordered.

| Arm | How it plans |
| --- | --- |
| `naive` | Stops in Gemini's suggestion order, cut into consecutive days of near-equal size. |
| `llm` | Gemini splits and orders the stops itself, seeing only names and visit times (not locations), under the same rules as the optimizer. |
| `aitinera` | The production algorithm: `partition_into_days` → `best_order` → `fastest_plan`. |

The rules are: every stop is used exactly once, there are exactly `days` days and each has at least one
stop, each day has at most `max_stops_per_day` stops, and each day's visit time is at most
`balance_tolerance` × the average. If the LLM breaks a rule, the plan goes back to it with the
violations listed, up to 3 attempts. It is never repaired; a trip where every attempt fails is recorded
with `"plan": null`.

The default run covers 10 cities × 1, 3 and 5 days (30 trips).

## Files

- `run_experiment.py`: runs the trips and writes `results/<city>-<days>d.json`.
- `llm_planner.py`: the LLM baseline (prompt, retry loop and rule checks).
- `results/`: the saved runs (October 2026, `gemini-3.8-flash`, thinking level `low`).
- Unit tests: `backend/tests/test_evaluation.py` (no network calls).

## Replicating

From `backend/`, with the dev dependencies installed (`.venv/bin/pip install -r requirements-dev.txt`)
and `GEMINI_API_KEY` and `GOOGLE_MAPS_SERVER_KEY` set in `backend/.env` (`vercel env pull .env`) or in
the environment:

```sh
.venv/bin/python -m evaluation.run_experiment                      # all cities, 1/3/5 days
.venv/bin/python -m evaluation.run_experiment --cities Paris Rome --days 3
.venv/bin/python -m evaluation.run_experiment --out /tmp/my-results  # keep the saved runs untouched
```

- Trips whose result file already exists are skipped, so an interrupted run can be resumed. To redo a
  trip, delete its file or use a new `--out` directory.
- A failed trip is logged and skipped; the rest still run.
- The run makes billable Gemini, Places and Routes calls. It uses the settings in `app/config.py`,
  so the same overrides as the app (such as `GEMINI_MODEL`) apply, and each result records the ones used.
- Expect different numbers from the saved runs: Gemini's suggestions aren't deterministic, and transit
  times depend on the schedule at the time of the run.

## Result format

Each JSON file holds the resolved city, the stops (name, visit minutes, coordinates), the settings,
the transit times in seconds for every pair any arm needs (`times_s`, keyed `"from,to"` by stop
index), and step timings. For each of `naive`, `llm`, `aitinera` and `aitinera_before_fallback`:

- `plan`: stop indices per day, in visiting order
- `travel_minutes`, `day_travel_minutes`: travel time, rounded per leg like the API response
- `day_visit_minutes`, `day_stops`, `violations`

`aitinera.fell_back_to_naive` is true when the naive plan traveled less and was used instead.
`llm.attempts` and `llm.failed_attempt_violations` record the retries.
