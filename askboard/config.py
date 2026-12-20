# owner: C | k, MIN_COVERAGE, MAX_ROUNDS, MAX_TOKENS (contract 8)
"""The numbers the pipeline runs on. Read them at call time (``config.MAX_ROUNDS``),
never copy them, so a test can change one and see the pipeline follow."""

k = 5                 # how many cards the Retriever returns (retrieval.k_default reads this)
MIN_COVERAGE = 0.5    # below this the pipeline refuses before any model call
MAX_ROUNDS = 3        # Analyst -> Critic rounds per question (contract 8)
MAX_TOKENS = 6000     # token cap per question (contract 8)
