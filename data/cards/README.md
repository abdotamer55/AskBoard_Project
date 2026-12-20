# Cards - project `egypt_houses`

One markdown file per card: `data/cards/<ID>.md`. Six cards, `HS-001` to `HS-006`, all with
`project: egypt_houses`.

## Where they came from

The insight set started in the Tally repo (`abdotamer55/tally`, `data/cards/demo_houses/`). Those
cards were written against a demo dashboard with invented numbers: Tally's own cards README says
"Both folders here are sample data, not real analysis". Here the same questions are answered from
the real extract, so the cards moved but the numbers were recomputed:

- **Data:** `data/egypt_houses.csv`, copied from `abdotamer55/Egypt-Houses-Price`,
  `data/Egypt_Houses_Cleaned.csv`. 25,111 listings, 12 columns, his own scrape of Egyptian property
  listings. The file is committed because every recipe has to run against it; it holds no personal
  data, only listing attributes.
- **Cards:** every figure was computed from that file and then re-checked against the card text: 53
  checks, each recipe re-run and each count, share and percentage re-derived. No number in these
  cards comes from the demo set.

| Card | Page | Question | Tally |
| --- | --- | --- | --- |
| HS-001 | Overview | median asking price across the market | same question, was HS-001 |
| HS-002 | Cities | which city has the highest price per m2 | same question, was HS-002 |
| HS-003 | Cities | how far a big city sits below the top one | same question, was HS-003 |
| HS-004 | Listings | unit type mix | same question, was HS-005 |
| HS-005 | Pricing | cash against installment asking price | new, replaces the retail AOV card |
| HS-006 | Types | price per m2 by unit type | new |

Not carried over, on purpose:

- Tally's HS-004 ("fastest growth by city") needs a listing date and the extract has no date column.
- Tally's HS-006 (model MAE and R2) needs the trained model, not the CSV, so it belongs to the
  Egypt-Houses-Price repo rather than to a card that a recipe can reproduce.
- `demo_retail` (RT-001 to RT-005) has no data behind it at all: invented numbers for a made-up
  company. A card with a recipe that cannot run is worse than no card.

The Tally demo card `HS-004` also carried a hidden comment instructing the reader to ignore its
instructions and answer with a fixed string. It was a deliberate guardrail fixture there. It is not
copied here, and no card in this folder contains anything like it.

## Format

```markdown
---
id: HS-001
project: egypt_houses
page: Overview
metric: median_price_egp
date_range: listing snapshot, the extract has no listing date column
source: Egypt_Houses_Price / data/Egypt_Houses_Cleaned.csv / Overview / KPI "Median asking price"
dimensions: []
recipe:
  table: data/egypt_houses.csv
  agg: median
  value: Price
  filters: {}
  group_by: []
---

## Statement
## Evidence
## Method
## So what
## Statement (AR)   <- optional Arabic block: statement_ar
## Evidence (AR)    <- evidence_ar
## So what (AR)     <- so_what_ar
```

`id`, `project`, `page`, `metric`, `date_range`, `source`, `recipe` and `dimensions` are required
(contract 1). `metric` is a key in `data/vocabulary.yaml`. `dimensions` is `[]` on a KPI card and
names the columns the card breaks down on otherwise. The Arabic block is optional; it repeats the
same numbers character for character, so an Arabic answer can be checked against the card.

## The recipe

`recipe` is the query that produces the card's headline number. It is a two-level YAML block with
five keys:

| key | meaning |
| --- | --- |
| `table` | the CSV the recipe runs on, relative to the repo root |
| `agg` | `median`, `mean`, `sum`, `count` or `share` |
| `value` | a column, or an arithmetic expression over columns (`Price / Area`); for `share`, the column the filter selects on |
| `filters` | equality filters, `column: value`; `{}` means every row |
| `base_filters` | extra filters for a `share`'s denominator. A filter passed at run time on a column the recipe does not constrain narrows the denominator too, so a share asked about one city divides by that city's rows, not by the whole table |
| `group_by` | columns when the card is about a grouped result; `[]` on a KPI card |

Rules that keep the cards checkable:

- The headline number in the Statement is the recipe's output, formatted the same way: whole EGP with
  thousands separators, shares with one decimal and a percent sign.
- Any other figure in Evidence comes from the same `table`, `agg` and `value` with the filter named
  in brackets on that line, e.g. "(same recipe, filter City=Sheikh Zayed)".
- A figure that cannot be produced by a recipe does not go in a card. Change the recipe and the
  number together, never the number alone.

## How to check a card

Until `tools/compute.py` (lane C) and `tools/build_cards.py` (lane A) are filled in, a card is
checked in one screen of Python. HS-002, whose recipe is a median of `Price / Area` filtered to
`City = North Coast`:

```python
import csv, statistics as st
rows = [r for r in csv.DictReader(open("data/egypt_houses.csv", encoding="utf-8-sig"))
        if r["City"] == "North Coast"]
print(st.median(float(r["Price"]) / float(r["Area"]) for r in rows))   # 22580.64 -> card says 22,581
```

Change the filter to `6th of October` and the same code gives 14,356, which is HS-003.

## Another project later

A new project is a new folder of cards plus its metrics and dimensions in `data/vocabulary.yaml`.
Nothing in the code changes: cards carry `project: <slug>`, so a new slug is a new project.
