# Contributing

Three lanes work in parallel: A (data, build, embeddings, retrieval), B (Arabic, spec, model interface, Analyst), C (contracts, Critic, pipeline, API, tests, eval, demo). `CODEOWNERS` maps every path to one lane.

## Branches

- `main` is protected. No direct pushes, no force pushes, ever.
- Work on a branch named after your lane: `a/<thing>`, `b/<thing>`, `c/<thing>`. Keep branches short lived.
- Open a pull request into `main` and ask for a review from someone in another lane.

## Pull requests

- CI has to be green. `python -m unittest discover -s tests` runs the same tests locally.
- One approval from another lane is enough for a normal change.
- Keep pull requests small and about one thing. If a change touches two lanes, split it.
- Never edit another lane's files. If you think a file in another lane is wrong, open an issue or a pull request against that lane's owner, do not edit it.
- Tests are the gate: when something breaks, the fix goes in the owner's file, not in the pipeline.

## Changing a contract

- A contract change is a pull request that touches `askboard/models.py` and `docs/CONTRACTS.md` together, and it needs all three approvals.
- A contract is not negotiable in chat. Agreeing verbally does not count: the pull request is the agreement.
- Adding a new refusal reason, a new trace step name, or a new field in a result is a contract change.

## Secrets

- No keys, tokens or `.env` files in the repo. Model keys go in environment variables locally.
- Never commit `data/export.xlsx`, `data/vectors.json` or anything under `.venv/`.

## The M0 rule

Nothing is real until the skeleton is green: contracts written, CI passing, and every lane able to `git clone` and run the tests without waiting for anyone.
