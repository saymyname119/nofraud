from unittest.mock import patch

import pytest

from app.scoring.model import get_model
from scripts.shadow_compare import ROOT, compare


@pytest.mark.parametrize("candidate", ["serving", "history"])
async def test_shadow_comparison_uses_isolated_ledger_and_no_gateway(candidate):
    active = get_model()
    with (
        patch("app.action.action_handler.execute") as execute,
        patch("app.database.get_engine") as live_database,
        patch("app.redis_history.history_cache") as redis,
    ):
        report = await compare(ROOT / "ml/artifact" / candidate)

    execute.assert_not_awaited()
    live_database.assert_not_called()
    redis.assert_not_called()
    assert get_model() is active
    assert report["models"]["active"] == active.version
    assert report["payments"] == report["scored_by_both"] == 18
    disagreements = [
        row["active"]["intended_action"] != row["candidate"]["intended_action"]
        for row in report["comparisons"]
    ]
    assert report["action_disagreements"] == sum(disagreements)
    for name in ("active", "candidate"):
        assert sum(report["intended_action_counts"][name].values()) == report["payments"]
        assert all(row[name]["effective_action"] == "PASS (shadow)" for row in report["comparisons"])
    if candidate == "history":
        assert report["mean_absolute_score_difference"] == report["action_disagreements"] == 0
    else:
        assert report["mean_absolute_score_difference"] > 0
        scenarios = {"No history", "Steady customer", "Recent payment burst"}
        scores = [row for row in report["comparisons"] if row["payment_id"] in scenarios]
        assert len(scores) == 3
        assert len({row["candidate"]["p_fraud"] for row in scores}) == 1
        assert len({row["active"]["p_fraud"] for row in scores}) > 1
