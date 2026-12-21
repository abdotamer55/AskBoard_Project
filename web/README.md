<!-- owner: C | the chat page: plain HTML, CSS and JS, no build step, nothing loaded from the network -->
# web/

The page `python -m askboard.serve` serves at `/`.

| file | what it is |
| --- | --- |
| `index.html` | the markup: the header with the project and the model, the empty state, the thread, the composer |
| `styles.css` | every style, hand-written: the colours, the cards, the states |
| `app.js` | posts the question to `/api/ask` and draws the three outcomes the pipeline can return |

Rules this page keeps:

- **Nothing from the network.** No framework, no CDN, no web font: the fonts are the ones the machine already has, and the logo comes from `../assets/`. It works with no internet at all.
- **The API is the source of truth.** The page reads `PipelineResult` as it comes (`answer`, `citations`, `refused`, `refusal_reason`, `needs_clarification`, `rounds`, `tokens_used`, `trace`) and never computes a number of its own.
- **Arabic first.** The page is `dir="rtl"`; the question box and the answer text are `dir="auto"`, so an Arabic answer reads right to left and an English one left to right.
- **The mock is enough.** Nothing here needs a model key: it runs on the offline mock like the tests do.

`GET /api/info` fills the two pills in the header (the project name, the card count and which model is answering), so the page says what is actually running instead of a fixed label.
