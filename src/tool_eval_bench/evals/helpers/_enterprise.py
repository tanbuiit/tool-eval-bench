"""Enterprise tier (3-scale) scoring helper.

Ported from the fork's ``evals/helpers.py`` (SP-0011) onto the relocated
``evals/helpers`` package: the tier rule itself lives in
``domain.scenarios.enterprise_tier`` (shared with the report renderers), and
this module keeps the evaluation-side convenience wrapper used by the runner.
"""

from __future__ import annotations

from tool_eval_bench.domain.scenarios import (
    ScenarioDefinition,
    ScenarioResult,
    ScenarioStatus,
    enterprise_tier,
)


def enterprise_score_earned(
    scenario: ScenarioDefinition,
    outcome: ScenarioResult | ScenarioStatus | str,
) -> int | None:
    """Map one scenario outcome to the 0–3 enterprise tier, or ``None``.

    The 3-scale enterprise grading keeps the 0–2 ``final_score`` untouched and
    adds a separate tier per scenario that opts in via
    ``ScenarioDefinition.enterprise_points`` (0–3):

    * ``enterprise_points is None`` (the default) — no enterprise rubric, so
      the scenario is excluded (the caller leaves it out of the aggregate).
    * FAIL → 0 · PARTIAL → 1 · PASS → 2.
    * PASS with full marks (2/2) on a scenario whose rubric tops out at 3
      (``enterprise_points >= 3``) → 3, the "enterprise-excellent" tier.
      Scenario packs refine what "excellent" means per scenario in their
      rubrics; the default treats a clean full-marks pass as excellent.

    Args:
        scenario: The graded ``ScenarioDefinition`` (or object with an
            ``enterprise_points`` attribute).
        outcome: The graded outcome — a ``ScenarioResult``, a
            ``ScenarioStatus``, or its string value ("pass"/"partial"/"fail").
    """
    enterprise_points = getattr(scenario, "enterprise_points", None)
    if isinstance(outcome, ScenarioResult):
        status = outcome.status
        points = outcome.points
    else:
        # A bare status carries no points evidence, so it can never prove the
        # "enterprise-excellent" tier — a plain PASS earns tier 2.
        status = (
            outcome if isinstance(outcome, ScenarioStatus) else ScenarioStatus(str(outcome).lower())
        )
        points = 1  # a sub-full-marks placeholder: PASS can never reach tier 3
    return enterprise_tier(status, points, enterprise_points)


__all__ = ["enterprise_score_earned"]
