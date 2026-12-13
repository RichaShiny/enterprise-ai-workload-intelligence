"""Offline contextual bandit with a disjoint, randomized evaluation sample."""
import argparse
import json
from dataclasses import dataclass
from math import isclose, log, sqrt
from random import Random
from statistics import fmean, stdev

from estimators.bandits import ips, snips

# Synthetic success probabilities and cost penalties in reward units.
COST = {"direct_small": .02, "verified_cascade": .09, "direct_frontier": .19}
SUCCESS = {
    "routine": dict(zip(COST, (.97, .985, .99))),
    "complex": dict(zip(COST, (.64, .94, .98))),
    "high_risk": {"direct_frontier": .96},
}


@dataclass(frozen=True)
class LoggedAction:
    context: str
    action: str
    probabilities: dict[str, float]
    reward: float


def observe(rng, context, action):
    return float(rng.random() < SUCCESS[context][action]) - COST[action]


def learn(rng, steps):
    # Context-specific UCB1. Only the chosen action's reward is observed.
    counts = {c: dict.fromkeys(actions, 0) for c, actions in SUCCESS.items()}
    totals = {c: dict.fromkeys(actions, 0.) for c, actions in SUCCESS.items()}
    for _ in range(steps):
        c = rng.choice(list(SUCCESS))
        n, rewards = counts[c], totals[c]

        def score(action):
            if not n[action]:
                return float("inf")
            return rewards[action] / n[action] + sqrt(2 * log(sum(n.values())) / n[action])

        chosen = max(n, key=score)
        totals[c][chosen] += observe(rng, c, chosen)
        counts[c][chosen] += 1
    if any(0 in n.values() for n in counts.values()):
        raise ValueError("More training observations required")
    return {c: max(n, key=lambda a: totals[c][a] / n[a]) for c, n in counts.items()}


def randomized_log(rng, size):
    for _ in range(size):
        c = rng.choice(list(SUCCESS))
        allowed = list(SUCCESS[c])
        action = rng.choice(allowed)
        yield LoggedAction(c, action, dict.fromkeys(allowed, 1 / len(allowed)),
                           observe(rng, c, action))


def evaluate(rows, policy):
    raw, normalized = ips.Estimator(), snips.Estimator()
    terms, weights = [], []
    for row in rows:
        probs = row.probabilities
        target = policy[row.context]
        if (target not in SUCCESS[row.context] or row.action not in SUCCESS[row.context]
                or not set(probs).issubset(SUCCESS[row.context])
                or not isclose(sum(probs.values()), 1.0)
                or not all(0 <= p <= 1 for p in probs.values())
                or not probs.get(target) or not probs.get(row.action)):
            raise ValueError("Invalid logging probabilities or no policy support")
        p = probs[row.action]
        match = float(row.action == target)
        for estimator in (raw, normalized):
            estimator.add_example(p, row.reward, match)
        weights.append(match / p)
        terms.append(row.reward * weights[-1])
    if len(terms) < 2 or not sum(weights):
        raise ValueError("Insufficient matching data")
    return {
        "ips": raw.get(), "snips": normalized.get(),
        "effective_sample_size": sum(weights)**2 / sum(w*w for w in weights),
        "matches": sum(w > 0 for w in weights),
    }, terms


def run(seed=42, train=6000, holdout=12000):
    learned = learn(Random(seed), train)
    rows = list(randomized_log(Random(seed + 1), holdout))
    baseline = {c: "direct_frontier" if c == "high_risk" else "direct_small" for c in SUCCESS}
    report = dict(scope="synthetic only", seed=seed, train=train, holdout=holdout)
    estimates = []
    for label, policy in (("baseline", baseline), ("learned", learned)):
        metrics, terms = evaluate(rows, policy)
        estimates.append(terms)
        # Simulator-only reference. Never fed to the policy or estimators.
        truth = fmean(SUCCESS[c][a] - COST[a] for c, a in policy.items())
        report[label] = dict(policy=policy, expected_reward=truth, **metrics)
    delta = [b - a for a, b in zip(*estimates)]
    margin = 1.96 * stdev(delta) / sqrt(holdout)
    report["paired_ips_gain"] = fmean(delta)
    report["approx_95pct_interval"] = [fmean(delta) - margin, fmean(delta) + margin]
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=42)
    print(json.dumps(run(seed=parser.parse_args().seed), indent=2))
