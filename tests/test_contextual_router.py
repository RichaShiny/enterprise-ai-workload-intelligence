import pytest

pytest.importorskip("estimators.bandits.ips")
from experiments.contextual_router import LoggedAction, evaluate, run


def test_holdout_and_safety():
    report = run()
    assert report == run()
    assert report["learned"]["policy"]["high_risk"] == "direct_frontier"
    assert report["learned"]["policy"]["complex"] == "verified_cascade"
    expected = report["learned"]["expected_reward"] - report["baseline"]["expected_reward"]
    low, high = report["approx_95pct_interval"]
    assert low < expected < high
    assert 0 < report["learned"]["effective_sample_size"] <= report["holdout"]


def test_known_weights():
    probs = {"direct_small": .25, "direct_frontier": .75}
    rows = [LoggedAction("routine", a, probs, .5) for a in probs]
    metrics, _ = evaluate(rows, {"routine": "direct_small"})
    assert metrics["ips"] == 1
    assert metrics["snips"] == .5
    assert metrics["effective_sample_size"] == 1


@pytest.mark.parametrize("probs", [
    {"direct_small": 1.0},
    {"direct_small": 0., "verified_cascade": 1.},
    {"direct_small": .4, "verified_cascade": .4},
])
def test_no_estimate_without_valid_support(probs):
    with pytest.raises(ValueError, match="support"):
        evaluate([LoggedAction("complex", "direct_small", probs, .7)],
                 {"complex": "verified_cascade"})
