<!-- owner: C | the demo script: one command, no API key, the three questions to run -->

# Demo script

No API key, no network, nothing to install (Python 3.10+).

```
python -m askboard.serve          # prints the URL, default http://127.0.0.1:8000
```

Run the three outcomes against it (or type them into the frontend):

```
curl -s -X POST localhost:8000/api/ask -H "Content-Type: application/json" \
  -d '{"question": "What is the median asking price across the market?"}'   # an answer: [HS-001]
curl -s -X POST localhost:8000/api/ask -H "Content-Type: application/json" \
  -d '{"question": "What is the rental yield in Cairo?"}'                   # a refusal: metric_not_covered
curl -s -X POST localhost:8000/api/ask -H "Content-Type: application/json" \
  -d '{"question": "إيه الوضع في السوق؟"}'                                  # one question back
```

Then show the evidence: `python eval/run_eval.py` and `python -m unittest discover -s tests`.

What to point at: the `trace` in each reply (spec, retrieve, analyze, critique, finalize), that the refusals spent 0 tokens,
and that a number the cards do not carry is rejected by the Critic.
