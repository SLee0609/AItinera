"""Baseline for the evaluation: Gemini plans the whole trip from the same verified stops.

The model sees each stop's name and visit time (not its location) and must split the stops into
days and order each day, under the same constraints the optimizer follows. Invalid plans are sent
back with the rules they break; they are never repaired.
"""

import logging
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field

from google import genai
from google.genai import types
from pydantic import BaseModel, ValidationError

log = logging.getLogger(__name__)


class DayRoute(BaseModel):
    stops: list[int]


class TripPlan(BaseModel):
    days: list[DayRoute]


PROMPT = """You are planning a {days}-day sightseeing trip to {city}. The traveler gets around by \
public transit and walking.

Here are the {n} attractions to visit, each with its index and typical visit time:
{stops}

Split these attractions into exactly {days} days and give the order to visit them within each day.
The goal is the least total travel time between consecutive attractions on the same day.

Rules:
- Use every attraction index from 0 to {last} exactly once.
- Use exactly {days} days, and give every day at least one attraction.
- Put at most {max_stops} attractions in any day.
- Keep each day's total visit time at most {cap} minutes.
- List each day's attraction indices in visiting order.
"""

RETRY = """Your plan breaks these rules:
{problems}

Return a corrected plan for the same {n} attractions that follows every rule."""


@dataclass
class LlmPlanResult:
    plan: list[list[int]] | None  # None if every attempt broke a rule
    attempts: int
    problems: list[list[str]] = field(default_factory=list)  # rule violations of each failed attempt


def stop_lines(names: Sequence[str], visit_minutes: Sequence[int]) -> str:
    return "\n".join(
        f"{i}. {name} ({m} min)" for i, (name, m) in enumerate(zip(names, visit_minutes, strict=True))
    )


def build_prompt(
    city: str, names: Sequence[str], visit_minutes: Sequence[int], days: int, max_stops: int, cap: float
):
    return PROMPT.format(
        city=city,
        days=days,
        n=len(names),
        last=len(names) - 1,
        stops=stop_lines(names, visit_minutes),
        max_stops=max_stops,
        cap=int(cap),
    )


def violations(
    plan: Sequence[Sequence[int]],
    visit_minutes: Sequence[int],
    days: int,
    max_stops: int,
    cap: float,
) -> list[str]:
    """Every rule the plan breaks, as messages the model can act on. Empty if the plan is valid."""
    n = len(visit_minutes)
    problems = []
    if len(plan) != days:
        problems.append(f"The plan has {len(plan)} days instead of {days}.")
    counts = Counter(i for day in plan for i in day)
    unknown = sorted(i for i in counts if not 0 <= i < n)
    if unknown:
        problems.append(f"Indices {unknown} are not attractions (valid indices are 0 to {n - 1}).")
    repeated = sorted(i for i, c in counts.items() if c > 1 and 0 <= i < n)
    if repeated:
        problems.append(f"Attractions {repeated} appear more than once.")
    missing = sorted(set(range(n)) - counts.keys())
    if missing:
        problems.append(f"Attractions {missing} are missing.")
    for d, day in enumerate(plan, start=1):
        if not day:
            problems.append(f"Day {d} has no attractions.")
        if len(day) > max_stops:
            problems.append(f"Day {d} has {len(day)} attractions; the limit is {max_stops}.")
        load = sum(visit_minutes[i] for i in day if 0 <= i < n)
        if load > cap:
            problems.append(f"Day {d} has {load} minutes of visits; the limit is {int(cap)}.")
    return problems


async def plan_with_llm(
    *,
    api_key: str,
    model: str,
    thinking_level: str,
    city: str,
    names: Sequence[str],
    visit_minutes: Sequence[int],
    days: int,
    max_stops: int,
    cap: float,
    attempts: int = 3,
) -> LlmPlanResult:
    config = types.GenerateContentConfig(
        response_mime_type="application/json",
        response_schema=TripPlan,
        temperature=0.4,
        thinking_config=types.ThinkingConfig(thinking_level=thinking_level.upper()) if thinking_level else None,
    )
    contents: list[types.Content] = [
        types.Content(
            role="user", parts=[types.Part(text=build_prompt(city, names, visit_minutes, days, max_stops, cap))]
        )
    ]
    result = LlmPlanResult(plan=None, attempts=0)
    client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=60_000))
    try:
        for attempt in range(1, attempts + 1):
            result.attempts = attempt
            response = await client.aio.models.generate_content(model=model, contents=contents, config=config)
            text = response.text or ""
            try:
                plan = [day.stops for day in TripPlan.model_validate_json(text).days]
                problems = violations(plan, visit_minutes, days, max_stops, cap)
            except ValidationError as err:
                problems = [f"The response is not valid JSON for the schema: {err.errors()[0]['msg']}."]
            if not problems:
                result.plan = plan
                return result
            log.info("LLM plan attempt %d for %s broke %d rules", attempt, city, len(problems))
            result.problems.append(problems)
            contents += [
                types.Content(role="model", parts=[types.Part(text=text)]),
                types.Content(
                    role="user",
                    parts=[
                        types.Part(text=RETRY.format(problems="\n".join(f"- {p}" for p in problems), n=len(names)))
                    ],
                ),
            ]
    finally:
        await client.aio.aclose()
    return result
