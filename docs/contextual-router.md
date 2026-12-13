# Offline contextual routing

Install the optional experiment with `python -m pip install -r requirements-bandit.txt`.
Run `python -m experiments.contextual_router --seed 42`. Tests use pytest.

This experiment has no connection to the API or a live provider. A contextual
bandit learns from the chosen action only. For each of three equally likely
synthetic workload classes, UCB1 explores available actions during training.
The action with the highest observed average reward per class becomes the
frozen policy. High-risk requests only permit direct frontier execution.
Reward is a success indicator minus an assumed cost penalty in utility units.
The success probabilities and penalties are explicit assumptions in the script.

On a separate sample, a uniform random policy logs each chosen action, its
reward and the full action probability distribution. Both candidate policies
are evaluated on these same rows with Vowpal Wabbit's inverse propensity
scoring (IPS) and self-normalized IPS estimators. A deterministic policy
receives weight 1/p for each matching action and zero otherwise. The report
includes match counts, effective sample size and the mean paired IPS difference.
Its approximate normal interval assumes independent holdout draws and is
conditional on this trained policy. It excludes training and simulator uncertainty.

With seed 42, 6,000 training decisions and 12,000 holdout rows, the learned
policy selects a verified cascade on complex requests. The baseline uses
direct small on both low-risk classes. Both select frontier on high-risk requests.
The estimated gain is 0.07527 utility units per request (approximate 95% interval
0.05421 to 0.09633). The simulator's known expected difference is 0.07667.

Do not treat these as provider results. Ordinary shadow logs lack randomized
action probabilities. They cannot establish the value of actions with zero
support. The evaluator rejects missing support for a target action. It assumes
the supplied probabilities are accurate and the sample represents deployment.
