from evaluation.llm_planner import build_prompt, violations
from evaluation.run_experiment import arm_metrics, consecutive_pairs, slug

VISITS = [60, 60, 60, 60, 60, 60]


def test_valid_plan_has_no_violations():
    assert violations([[0, 2, 1], [5, 4, 3]], VISITS, days=2, max_stops=8, cap=225) == []


def test_wrong_day_count_and_empty_day():
    problems = violations([[0, 1, 2, 3, 4, 5], []], VISITS, days=3, max_stops=8, cap=1000)
    assert "The plan has 2 days instead of 3." in problems
    assert "Day 2 has no attractions." in problems


def test_missing_repeated_and_unknown_indices():
    problems = violations([[0, 1, 1], [2, 3, 9]], VISITS, days=2, max_stops=8, cap=1000)
    assert "Indices [9] are not attractions (valid indices are 0 to 5)." in problems
    assert "Attractions [1] appear more than once." in problems
    assert "Attractions [4, 5] are missing." in problems


def test_stop_and_time_limits():
    problems = violations([[0, 1, 2, 3, 4], [5]], VISITS, days=2, max_stops=4, cap=225)
    assert "Day 1 has 5 attractions; the limit is 4." in problems
    assert "Day 1 has 300 minutes of visits; the limit is 225." in problems
    assert len(problems) == 2


def test_prompt_lists_names_and_visit_times_but_not_locations():
    prompt = build_prompt("Paris, France", ["Louvre", "Eiffel Tower"], [180, 120], days=1, max_stops=8, cap=375)
    assert "0. Louvre (180 min)" in prompt
    assert "1. Eiffel Tower (120 min)" in prompt
    assert "at most 375 minutes" in prompt
    assert "lat" not in prompt.lower()


def test_arm_metrics_scores_with_rounded_legs():
    times = {(0, 1): 89.0, (1, 2): 91.0, (3, 4): 600.0}
    m = arm_metrics([[0, 1, 2], [3, 4]], times, [30] * 5, days=2, max_stops=8, cap=100)
    assert m["travel_minutes"] == 1 + 2 + 10
    assert m["day_travel_minutes"] == [3, 10]
    assert m["day_visit_minutes"] == [90, 60]
    assert m["violations"] == []


def test_helpers():
    assert consecutive_pairs([[2, 0, 1], [3]]) == {(2, 0), (0, 1)}
    assert slug("Mexico City") == "mexico-city"
