<!-- owner: C | the chat page: plain HTML, CSS and JS, no build step, nothing loaded from the network -->
# web/

The page `python -m askboard.serve` serves at `/`.

| file | what it is |
| --- | --- |
| `index.html` | the markup: the header with the project and the model, the empty state, the thread, the composer |
| `styles.css` | every style, hand-written: the colours, the cards, the states, and the `@font-face` for Cairo |
| `app.js` | posts the question to `/api/ask` and draws the three outcomes the pipeline can return |
| `assets/fonts/` | the Cairo typeface the page sets its text in, shipped with the repo |

Rules this page keeps:

- **Nothing from the network.** No framework, no CDN, no font request: the typeface is Cairo, and its files are in `web/assets/fonts/` (`cairo-OFL.txt` beside them, SIL Open Font License 1.1). The logo comes from `../assets/`. It works with no internet at all.
- **The API is the source of truth.** The page reads `PipelineResult` as it comes (`answer`, `citations`, `refused`, `refusal_reason`, `needs_clarification`, `rounds`, `tokens_used`, `trace`) and never computes a number of its own.
- **Arabic first.** The page is `dir="rtl"`; the question box and the answer text are `dir="auto"`, so an Arabic answer reads right to left and an English one left to right. Arabic lines get more leading than the Latin ones, and a number in an answer is set heavier and tabular so it reads at a glance.
- **The mock is enough.** Nothing here needs a model key: it runs on the offline mock like the tests do.

`GET /api/info` labels the page: the dataset name in the header, the landing line, the
question chips, the card count and which model is answering. The words come from
`data/project.yaml`, so pointing the project at another dashboard renames the page without
touching these three files. What ships in `index.html` is only the fallback the API replaces,
so the page still reads correctly if the request fails.
