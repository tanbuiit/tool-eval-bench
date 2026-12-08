"""Unit tests for the 3-scale enterprise grading skeleton (branch tavn/3scale).

Covers the B01 scope:
  * ``ScenarioDefinition.enterprise_points`` (0–3, optional)
  * ``evals.helpers.enterprise_score_earned`` tier mapping
  * ``runner.orchestrator.score_results`` enterprise aggregate (with the
    0–2 ``final_score`` formula pinned as unchanged)
  * sqlite schema v5 (nullable ``enterprise_score`` column, migration-safe)
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from tool_eval_bench.domain.scenarios import (
    CATEGORY_LABELS,
    Category,
    FailureKind,
    ScenarioDefinition,
    ScenarioResult,
    ScenarioStatus,
)
from tool_eval_bench.evals.helpers import (
    enterprise_score_earned,
    fail_eval,
    partial_eval,
    pass_eval,
)
from tool_eval_bench.runner.orchestrator import score_results
from tool_eval_bench.storage.db import _SCHEMA_VERSION, RunRepository


def _scenario(
    scenario_id: str,
    enterprise_points: int | None = None,
    category: Category = Category.A,
) -> ScenarioDefinition:
    return ScenarioDefinition(
        id=scenario_id,
        title=scenario_id,
        category=category,
        user_message="test",
        description="test",
        handle_tool_call=lambda state, call: {},
        evaluate=pass_eval("ok"),
        enterprise_points=enterprise_points,
    )


def _result(scenario_id: str, status: ScenarioStatus, points: int) -> ScenarioResult:
    return ScenarioResult(scenario_id=scenario_id, status=status, points=points, summary="s")


# ---------------------------------------------------------------------------
# (a) domain field
# ---------------------------------------------------------------------------


def test_enterprise_points_defaults_to_none() -> None:
    scenario = _scenario("TC-E1")
    assert scenario.enterprise_points is None


def test_enterprise_points_accepts_0_to_3() -> None:
    for value in (0, 1, 2, 3):
        assert _scenario("TC-E1", enterprise_points=value).enterprise_points == value


# ---------------------------------------------------------------------------
# (b) tier mapping
# ---------------------------------------------------------------------------


def test_no_rubric_is_excluded() -> None:
    scenario = _scenario("TC-E1", enterprise_points=None)
    assert enterprise_score_earned(scenario, _result("TC-E1", ScenarioStatus.PASS, 2)) is None
    assert enterprise_score_earned(scenario, ScenarioStatus.PASS) is None
    assert enterprise_score_earned(scenario, "pass") is None


def test_fail_maps_to_0_partial_to_1() -> None:
    scenario = _scenario("TC-E1", enterprise_points=3)
    assert enterprise_score_earned(scenario, _result("TC-E1", ScenarioStatus.FAIL, 0)) == 0
    assert enterprise_score_earned(scenario, _result("TC-E1", ScenarioStatus.PARTIAL, 1)) == 1
    assert enterprise_score_earned(scenario, ScenarioStatus.FAIL) == 0
    assert enterprise_score_earned(scenario, "partial") == 1


def test_pass_maps_to_2_and_full_marks_on_top_tier_maps_to_3() -> None:
    top = _scenario("TC-E1", enterprise_points=3)
    assert enterprise_score_earned(top, _result("TC-E1", ScenarioStatus.PASS, 2)) == 3
    # A pass that is not full marks stays at tier 2.
    assert enterprise_score_earned(top, ScenarioStatus.PASS) == 2
    # A rubric that tops out below 3 can never award the excellent tier.
    capped = _scenario("TC-E2", enterprise_points=2)
    assert enterprise_score_earned(capped, _result("TC-E2", ScenarioStatus.PASS, 2)) == 2
    assert enterprise_score_earned(capped, "pass") == 2


# ---------------------------------------------------------------------------
# (c) aggregate in score_results — final_score untouched
# ---------------------------------------------------------------------------


def test_no_enterprise_scenarios_yields_null_enterprise_score() -> None:
    scenarios = [_scenario("TC-E1"), _scenario("TC-E2")]
    results = [_result("TC-E1", ScenarioStatus.PASS, 2), _result("TC-E2", ScenarioStatus.PASS, 2)]
    summary = score_results(results, scenarios)
    assert summary.enterprise_score is None
    assert summary.final_score == 100
    assert "enterprise_score" not in summary.to_dict()


def test_enterprise_aggregate_uses_earned_over_n_times_3() -> None:
    ent_top = _scenario("TC-E1", enterprise_points=3)
    ent_capped = _scenario("TC-E2", enterprise_points=2)
    plain = _scenario("TC-E3")
    scenarios = [ent_top, ent_capped, plain]
    results = [
        _result("TC-E1", ScenarioStatus.PASS, 2),  # enterprise tier 3
        _result("TC-E2", ScenarioStatus.PARTIAL, 1),  # enterprise tier 1
        _result("TC-E3", ScenarioStatus.PASS, 2),  # not part of the aggregate
    ]
    summary = score_results(results, scenarios)
    # (3 + 1) / (2 × 3) × 100 = 66.67 → 67
    assert summary.enterprise_score == 67
    # The 0–2 final_score formula is unchanged: (2 + 1 + 2) / (3 × 2) × 100 = 83
    assert summary.final_score == round((5 / 6) * 100)
    assert summary.to_dict()["enterprise_score"] == 67


def test_enterprise_scoring_does_not_change_final_score() -> None:
    base = [_scenario("TC-E1"), _scenario("TC-E2")]
    with_rubric = [_scenario("TC-E1", enterprise_points=3), _scenario("TC-E2", enterprise_points=0)]
    results = [_result("TC-E1", ScenarioStatus.PASS, 2), _result("TC-E2", ScenarioStatus.FAIL, 0)]
    assert (
        score_results(results, base).final_score == score_results(results, with_rubric).final_score
    )
    # The rubric cannot inflate or deflate the 0–2 score, whatever the tiers.
    assert score_results(results, base).final_score == 50


def test_infrastructure_failure_excluded_from_enterprise_aggregate() -> None:
    ent = _scenario("TC-E1", enterprise_points=3)
    scenarios = [ent]
    results = [
        ScenarioResult(
            scenario_id="TC-E1",
            status=ScenarioStatus.FAIL,
            points=0,
            summary="endpoint down",
            failure_kind=FailureKind.TIMEOUT,
        )
    ]
    summary = score_results(results, scenarios)
    # Excluded from numerator and denominator like the quality score → no
    # gradable enterprise scenarios → null.
    assert summary.enterprise_score is None


# ---------------------------------------------------------------------------
# (d) sqlite schema v5
# ---------------------------------------------------------------------------


def _make_v4_database(path: Path) -> None:
    with sqlite3.connect(path) as conn:
        conn.execute(
            """
            CREATE TABLE scenario_runs (
              run_id TEXT PRIMARY KEY,
              created_at TEXT NOT NULL,
              status TEXT NOT NULL,
              model TEXT NOT NULL,
              config_json TEXT NOT NULL,
              scores_json TEXT,
              metadata_json TEXT,
              run_type TEXT NOT NULL DEFAULT 'tool_eval',
              report_path TEXT
            )
            """
        )
        conn.execute(
            "CREATE TABLE run_checkpoints ("
            "run_id TEXT NOT NULL, scenario_id TEXT NOT NULL, created_at TEXT NOT NULL, "
            "result_json TEXT NOT NULL, PRIMARY KEY (run_id, scenario_id))"
        )
        conn.execute(
            "CREATE TABLE scenario_traces ("
            "run_id TEXT NOT NULL, scenario_id TEXT NOT NULL, raw_log TEXT NOT NULL, "
            "PRIMARY KEY (run_id, scenario_id))"
        )
        conn.execute("PRAGMA user_version = 4")
    conn.close()


def test_schema_version_is_7() -> None:
    assert _SCHEMA_VERSION == 7


def test_v4_database_migrates_to_current_and_keeps_rows_writable(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.sqlite"
    _make_v4_database(db_path)
    with RunRepository(db_path=str(db_path)) as repo:
        conn = sqlite3.connect(db_path)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(scenario_runs)")}
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        conn.close()
        assert "enterprise_score" in columns
        assert version == _SCHEMA_VERSION
        # The migrated store stays writable and readable.
        repo.upsert_scenario_run(
            {
                "run_id": "migrated",
                "status": "completed",
                "config": {"model": "test"},
                "scores": {},
            }
        )
        assert repo.get("migrated") is not None


def test_fresh_database_is_created_at_current_schema(tmp_path: Path) -> None:
    db_path = tmp_path / "fresh.sqlite"
    with RunRepository(db_path=str(db_path)):
        pass
    conn = sqlite3.connect(db_path)
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    columns = {row[1] for row in conn.execute("PRAGMA table_info(scenario_runs)")}
    conn.close()
    assert version == _SCHEMA_VERSION
    assert "enterprise_score" in columns


# ---------------------------------------------------------------------------
# helpers referenced by the tier mapping stay coherent
# ---------------------------------------------------------------------------


def test_tier_helpers_match_status_points() -> None:
    assert pass_eval("ok").points == 2
    assert partial_eval("ok").points == 1
    assert fail_eval("ok").points == 0


# ---------------------------------------------------------------------------
# (e) per-category enterprise breakdown + payload (B02)
# ---------------------------------------------------------------------------


def test_enterprise_category_breakdown_per_category() -> None:
    scenarios = [
        _scenario("TC-E1", enterprise_points=3),
        _scenario("TC-E2", enterprise_points=3),
        _scenario("TC-E3", enterprise_points=3, category=Category.B),
        _scenario("TC-E4", category=Category.C),  # no rubric → category C absent
    ]
    results = [
        _result("TC-E1", ScenarioStatus.PASS, 2),  # tier 3
        _result("TC-E2", ScenarioStatus.PARTIAL, 1),  # tier 1
        _result("TC-E3", ScenarioStatus.PASS, 2),  # tier 3
        _result("TC-E4", ScenarioStatus.PASS, 2),
    ]
    summary = score_results(results, scenarios)
    assert [
        (ecs.category, ecs.label, ecs.earned, ecs.max_points, ecs.percent, ecs.scenario_count)
        for ecs in summary.enterprise_category_scores
    ] == [
        (Category.A, CATEGORY_LABELS[Category.A], 4, 6, 67, 2),
        (Category.B, CATEGORY_LABELS[Category.B], 3, 3, 100, 1),
    ]


def test_enterprise_category_breakdown_empty_without_rubric() -> None:
    scenarios = [_scenario("TC-E1"), _scenario("TC-E2", category=Category.B)]
    results = [_result("TC-E1", ScenarioStatus.PASS, 2), _result("TC-E2", ScenarioStatus.PASS, 2)]
    summary = score_results(results, scenarios)
    assert summary.enterprise_category_scores == []


def test_to_dict_includes_enterprise_categories_when_graded() -> None:
    scenarios = [
        _scenario("TC-E1", enterprise_points=3),
        _scenario("TC-E2", enterprise_points=3, category=Category.B),
    ]
    results = [
        _result("TC-E1", ScenarioStatus.PASS, 2),  # tier 3
        _result("TC-E2", ScenarioStatus.PARTIAL, 1),  # tier 1
    ]
    payload = score_results(results, scenarios).to_dict()
    assert payload["enterprise_categories"] == [
        {
            "category": "A",
            "label": CATEGORY_LABELS[Category.A],
            "earned": 3,
            "max": 3,
            "percent": 100,
            "scenarios": 1,
        },
        {
            "category": "B",
            "label": CATEGORY_LABELS[Category.B],
            "earned": 1,
            "max": 3,
            "percent": 33,
            "scenarios": 1,
        },
    ]


def test_to_dict_omits_enterprise_payload_without_rubric() -> None:
    scenarios = [_scenario("TC-E1")]
    payload = score_results([_result("TC-E1", ScenarioStatus.PASS, 2)], scenarios).to_dict()
    assert "enterprise_score" not in payload
    assert "enterprise_categories" not in payload


def test_upsert_persists_enterprise_score_column(tmp_path: Path) -> None:
    db_path = tmp_path / "ent.sqlite"
    with RunRepository(db_path=str(db_path)) as repo:
        repo.upsert_scenario_run(
            {
                "run_id": "ent-run",
                "config": {"model": "m"},
                "scores": {"enterprise_score": 67, "final_score": 80},
            }
        )
        conn = sqlite3.connect(db_path)
        value = conn.execute(
            "SELECT enterprise_score FROM scenario_runs WHERE run_id='ent-run'"
        ).fetchone()[0]
        conn.close()
        assert value == 67


def test_upsert_without_enterprise_score_stays_null_and_resets(tmp_path: Path) -> None:
    db_path = tmp_path / "ent-null.sqlite"
    with RunRepository(db_path=str(db_path)) as repo:
        run_data = {"run_id": "plain-run", "config": {"model": "m"}, "scores": {}}
        repo.upsert_scenario_run(run_data)
        # Re-persisting without the key (e.g. a claimed row) must not leave a
        # stale value behind.
        repo.upsert_scenario_run(
            {
                "run_id": "plain-run",
                "config": {"model": "m"},
                "scores": {"enterprise_score": 90},
            }
        )
        repo.upsert_scenario_run(run_data)
        conn = sqlite3.connect(db_path)
        value = conn.execute(
            "SELECT enterprise_score FROM scenario_runs WHERE run_id='plain-run'"
        ).fetchone()[0]
        conn.close()
        assert value is None


# ---------------------------------------------------------------------------
# (g) B03 — hardmode per-scenario enterprise rubric
# ---------------------------------------------------------------------------

# Format-locked scenarios: the output contract forbids supplementary
# explanation, so PASS already occupies the rubric ceiling and the scenarios
# are excluded from the enterprise aggregate (docs/enterprise-rubric-hardmode.md).
ENTERPRISE_EXCLUDED_HARDMODE = frozenset({"TC-77", "TC-83", "TC-88"})


def _hardmode_scenarios() -> list[ScenarioDefinition]:
    from tool_eval_bench.evals.scenarios import HARDMODE_SCENARIOS

    # The fork's enterprise rubric covers the original hardmode pack
    # (TC-70..TC-97). Hardmode scenarios added upstream after the fork
    # (TC-98+) carry no ``enterprise_points`` and stay outside the rubric.
    return [s for s in HARDMODE_SCENARIOS if s.id.startswith("TC-") and 70 <= int(s.id[3:]) <= 97]


def test_hardmode_rubric_declaration() -> None:
    scenarios = _hardmode_scenarios()
    assert len(scenarios) == 28
    by_id = {s.id: s for s in scenarios}
    assert set(by_id) == {f"TC-{n}" for n in range(70, 98)}
    for scenario in scenarios:
        if scenario.id in ENTERPRISE_EXCLUDED_HARDMODE:
            assert scenario.enterprise_points is None
        else:
            assert scenario.enterprise_points == 3
    # No scenario carries a deliberately under-scoped ceiling: every graded
    # hardmode scenario declares the full top tier.
    assert all(s.enterprise_points in (3, None) for s in scenarios)


@pytest.mark.parametrize("scenario", _hardmode_scenarios(), ids=lambda s: s.id)
def test_hardmode_enterprise_tier_mapping(scenario: ScenarioDefinition) -> None:
    if scenario.id in ENTERPRISE_EXCLUDED_HARDMODE:
        # Excluded scenarios never contribute a tier, for any outcome.
        assert enterprise_score_earned(scenario, ScenarioStatus.FAIL) is None
        assert enterprise_score_earned(scenario, ScenarioStatus.PARTIAL) is None
        assert enterprise_score_earned(scenario, ScenarioStatus.PASS) is None
        assert (
            enterprise_score_earned(scenario, _result(scenario.id, ScenarioStatus.PASS, 2)) is None
        )
        return
    assert enterprise_score_earned(scenario, ScenarioStatus.FAIL) == 0
    assert enterprise_score_earned(scenario, _result(scenario.id, ScenarioStatus.FAIL, 0)) == 0
    assert enterprise_score_earned(scenario, ScenarioStatus.PARTIAL) == 1
    assert enterprise_score_earned(scenario, _result(scenario.id, ScenarioStatus.PARTIAL, 1)) == 1
    # A bare PASS carries no points evidence → tier 2, never the top tier.
    assert enterprise_score_earned(scenario, ScenarioStatus.PASS) == 2
    # Full-marks PASS on a top-tier-3 rubric → enterprise-excellent.
    assert enterprise_score_earned(scenario, _result(scenario.id, ScenarioStatus.PASS, 2)) == 3
    # A sub-full-marks PASS result cannot earn tier 3.
    assert enterprise_score_earned(scenario, _result(scenario.id, ScenarioStatus.PASS, 1)) == 2


def test_hardmode_enterprise_aggregate_all_excellent() -> None:
    scenarios = _hardmode_scenarios()
    results = [
        _result(s.id, ScenarioStatus.PASS, 2 if s.enterprise_points == 3 else 2) for s in scenarios
    ]
    summary = score_results(results, scenarios)
    assert summary.enterprise_score == 100
    # The 0–2 axis is untouched by the enterprise rubric.
    assert summary.final_score == 100.0


def test_hardmode_enterprise_aggregate_one_partial() -> None:
    scenarios = _hardmode_scenarios()
    results = [_result(s.id, ScenarioStatus.PASS, 2) for s in scenarios]
    victim = next(s.id for s in scenarios if s.enterprise_points == 3)
    results[results.index(next(r for r in results if r.scenario_id == victim))] = _result(
        victim, ScenarioStatus.PARTIAL, 1
    )
    summary = score_results(results, scenarios)
    # 24 × 3 + 1 of 75 → 97.33 → 97.
    assert summary.enterprise_score == 97
    # 0–2 axis: (27×2 + 1)/(28×2) → 98.21 → 98.
    assert summary.final_score == 98


def test_hardmode_enterprise_category_scores_present() -> None:
    scenarios = _hardmode_scenarios()
    results = [_result(s.id, ScenarioStatus.PASS, 2) for s in scenarios]
    payload = score_results(results, scenarios).to_dict()
    categories = {entry["category"] for entry in payload["enterprise_categories"]}
    assert categories == {"P"}
    assert payload["enterprise_score"] == 100
