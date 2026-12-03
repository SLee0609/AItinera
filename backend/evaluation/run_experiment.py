"""Controlled comparison of three itineraries built from the same verified stops.

- naive: the stops in the LLM's priority order, cut into consecutive days
- llm: Gemini splits the stops into days and orders them, given names and visit times only
- aitinera: `partition_into_days` + `best_order` + `fastest_plan`, as in the API

All three are scored with the same Google Routes transit times. Each trip is written to
`results/<city>-<days>d.json`; existing files are skipped, so the run can be resumed.

Usage (from backend/): .venv/bin/python -m evaluation.run_experiment [--cities Paris Rome] [--days 1 3 5]
"""

import argparse
import asyncio
import json
import logging
import re
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path

import httpx

from app.algorithm.baseline import baseline_pairs, fastest_plan, naive_days, route_minutes
from app.algorithm.clustering import partition_into_days
from app.algorithm.ordering import TravelTimes, best_order, intra_day_pairs
from app.config import get_settings
from app.pipeline import HTTP_TIMEOUT_S
from app.services import gemini, places, routes

from .llm_planner import plan_with_llm, violations

log = logging.getLogger("evaluation")

CITIES = [
    "Paris",
    "Barcelona, Spain",  # plain "Barcelona" resolves to a nearby restaurant from New Haven
    "Rome",
    "London",
    "New York",
    "Tokyo",
    "Istanbul",
    "Mexico City",
    "Bangkok",
    "Sydney",
]
DAYS = [1, 3, 5]
RESULTS_DIR = Path(__file__).parent / "results"


def slug(city: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", city.lower()).strip("-")


def consecutive_pairs(plan: Sequence[Sequence[int]]) -> set[tuple[int, int]]:
    return {(a, b) for day in plan for a, b in pairwise(day)}


def arm_metrics(
    plan: Sequence[Sequence[int]],
    times: TravelTimes,
    visit_minutes: Sequence[int],
    days: int,
    max_stops: int,
    cap: float,
) -> dict:
    return {
        "plan": [list(d) for d in plan],
        "travel_minutes": route_minutes(plan, times),
        "day_travel_minutes": [route_minutes([d], times) for d in plan],
        "day_visit_minutes": [sum(visit_minutes[i] for i in d) for d in plan],
        "day_stops": [len(d) for d in plan],
        "violations": violations(plan, visit_minutes, days, max_stops, cap),
    }


async def run_trip(client: httpx.AsyncClient, query: str, days: int) -> dict:
    s = get_settings()
    key = s.google_maps_server_key
    timings: dict[str, float] = {}

    t = time.perf_counter()
    city = await places.resolve_city(client, key, query)
    candidates = await gemini.suggest_attractions(
        api_key=s.gemini_api_key,
        model=s.gemini_model,
        thinking_level=s.gemini_thinking_level,
        city=city.name,
        days=days,
        count=s.candidates_per_day * days,
    )
    timings["suggest_s"] = time.perf_counter() - t

    t = time.perf_counter()
    attractions = await places.resolve_attractions(
        client,
        key,
        candidates,
        city,
        target=s.attractions_per_day * days,
        days=days,
        padding_km=s.city_padding_km,
    )
    timings["verify_s"] = time.perf_counter() - t

    points = [a.location for a in attractions]
    visits = [a.visit_minutes for a in attractions]
    n = len(attractions)
    cap = sum(visits) / days * s.balance_tolerance

    t = time.perf_counter()
    groups = partition_into_days(points, visits, days, s.max_stops_per_day, s.balance_tolerance)
    timings["partition_s"] = time.perf_counter() - t

    t = time.perf_counter()
    llm = await plan_with_llm(
        api_key=s.gemini_api_key,
        model=s.gemini_model,
        thinking_level=s.gemini_thinking_level,
        city=city.name,
        names=[a.name for a in attractions],
        visit_minutes=visits,
        days=days,
        max_stops=s.max_stops_per_day,
        cap=cap,
    )
    timings["llm_plan_s"] = time.perf_counter() - t

    pairs = intra_day_pairs(groups) | baseline_pairs(n, days)
    if llm.plan is not None:
        pairs |= consecutive_pairs(llm.plan)
    t = time.perf_counter()
    times = await routes.transit_times(client, key, points, pairs, routes.departure_time(city.time_zone))
    timings["routes_s"] = time.perf_counter() - t

    t = time.perf_counter()
    optimized = [best_order(g, times)[0] for g in groups]
    timings["order_s"] = time.perf_counter() - t
    final = fastest_plan(optimized, n, days, times)

    def metrics(plan: Sequence[Sequence[int]]) -> dict:
        return arm_metrics(plan, times, visits, days, s.max_stops_per_day, cap)

    return {
        "query": query,
        "city": city.name,
        "days": days,
        "run_at": datetime.now(UTC).isoformat(),
        "settings": {
            "gemini_model": s.gemini_model,
            "gemini_thinking_level": s.gemini_thinking_level,
            "attractions_per_day": s.attractions_per_day,
            "candidates_per_day": s.candidates_per_day,
            "max_stops_per_day": s.max_stops_per_day,
            "balance_tolerance": s.balance_tolerance,
        },
        "cap_minutes": cap,
        "attractions": [
            {
                "name": a.name,
                "visit_minutes": a.visit_minutes,
                "neighborhood": a.neighborhood,
                "lat": a.location.lat,
                "lng": a.location.lng,
            }
            for a in attractions
        ],
        "matrix_elements": len(pairs),
        "times_s": {f"{a},{b}": v for (a, b), v in sorted(times.items())},
        "timings": timings,
        "naive": metrics(naive_days(n, days)),
        "llm": {
            **(metrics(llm.plan) if llm.plan is not None else {"plan": None}),
            "attempts": llm.attempts,
            "failed_attempt_violations": llm.problems,
        },
        "aitinera": {**metrics(final), "fell_back_to_naive": final != optimized},
        "aitinera_before_fallback": metrics(optimized),
    }


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cities", nargs="+", default=CITIES)
    parser.add_argument("--days", nargs="+", type=int, default=DAYS)
    parser.add_argument("--out", type=Path, default=RESULTS_DIR)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    args.out.mkdir(parents=True, exist_ok=True)

    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT_S) as client:
        for query in args.cities:
            for days in args.days:
                path = args.out / f"{slug(query)}-{days}d.json"
                if path.exists():
                    log.info("Skipping %s (already done)", path.name)
                    continue
                try:
                    trip = await run_trip(client, query, days)
                except Exception:
                    log.exception("Trip %s, %d days failed", query, days)
                    continue
                path.write_text(json.dumps(trip, indent=2, ensure_ascii=False) + "\n")
                log.info(
                    "%s %dd: naive %d, llm %s, aitinera %d min",
                    query,
                    days,
                    trip["naive"]["travel_minutes"],
                    trip["llm"].get("travel_minutes", "failed"),
                    trip["aitinera"]["travel_minutes"],
                )


if __name__ == "__main__":
    asyncio.run(main())
