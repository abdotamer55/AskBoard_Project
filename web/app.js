/* owner: C | the AskBoard chat UI: plain DOM, no framework, no CDN, no network but this origin */
(function () {
  "use strict";

  var form = document.getElementById("ask-form");
  var input = document.getElementById("question");
  var button = document.getElementById("ask-button");
  var chat = document.getElementById("chat");
  var thread = document.getElementById("thread");
  var empty = document.getElementById("empty");
  var suggestions = document.getElementById("suggestions");
  var projectPill = document.getElementById("project-pill");
  var projectName = document.getElementById("project-name");
  var emptyTitle = document.getElementById("empty-title");
  var modelPill = document.getElementById("model-pill");

  /* The words the UI itself says. Arabic, because the page is. */
  var LABELS = {
    answer: "إجابة من الكروت",
    refusal: "مش مغطي في الكروت",
    clarify: "سؤال توضيحي",
    error: "حصل خطأ",
    thinking: "بيدوّر في الكروت…",
    rounds: "جولات",
    tokens: "توكِن",
    noModel: "مفيش موديل اتنده",
    trace: "التتبع",
    askPrefix: "اسأل عن ",
    placeholder: "اكتب سؤالك... مثال: "
  };

  /* refusal_reason -> the sentence a person reads. The code itself is shown too. */
  var REASONS = {
    metric_not_covered: "المؤشر مش موجود في القاموس",
    low_coverage: "مفيش كارت قريب من السؤال",
    no_card_for_number: "مفيش كارت فيه الرقم ده",
    not_covered: "الموديل شاف إن الكروت مش مغطية السؤال",
    number_not_in_card: "رقم مش موجود في الكارت",
    critic_rejected: "الناقد رفض الإجابة",
    budget_exceeded: "الميزانية خلصت"
  };

  /* trace step name (contract 5) -> Arabic */
  var STEPS = {
    spec: "تحليل السؤال",
    retrieve: "استرجاع الكروت",
    compute: "حساب الرقم",
    analyze: "صياغة الإجابة",
    critique: "مراجعة الإجابة",
    finalize: "الإنهاء"
  };

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function number(value) {
    var n = typeof value === "number" ? value : parseInt(value, 10);
    if (!isFinite(n)) return String(value === undefined ? 0 : value);
    return n.toLocaleString("en-US");
  }

  function scrollToEnd() {
    chat.scrollTop = chat.scrollHeight;
  }

  function startThread() {
    if (empty && empty.parentNode) empty.parentNode.removeChild(empty);
    empty = null;
    thread.hidden = false;
  }

  /* ---------- one card ---------- */

  function card(kind, headText) {
    var box = el("article", "card " + kind);
    var head = el("div", "card-head");
    head.appendChild(el("span", "dot"));
    head.appendChild(el("span", null, headText));
    box.appendChild(head);
    return box;
  }

  function cardText(text) {
    var p = el("p", "card-text");
    p.setAttribute("dir", "auto"); /* an Arabic answer reads right to left, an English one left to right */
    p.setAttribute("lang", /[\u0600-\u06FF]/.test(text || "") ? "ar" : "en"); /* Arabic lines get the deeper leading */
    paintNumbers(p, String(text || ""));
    return p;
  }

  /* A number inside an answer is what the answer is about, so it is set in its own
     span: heavier, tabular, isolated from the direction of the sentence around it.
     A digit that is part of a word or an id (HS-001, A3) is left alone. */
  var NUMBER = /\d[\d,]*(?:\.\d+)?%?(?:\s?(?:EGP|LE|ج\.م|جنيه))?/g;

  function startsNumber(text, at) {
    if (at === 0) return true;
    return !/[A-Za-z0-9_\-\/]/.test(text.charAt(at - 1));
  }

  function paintNumbers(node, text) {
    var last = 0;
    var found;
    NUMBER.lastIndex = 0;
    while ((found = NUMBER.exec(text)) !== null) {
      var value = found[0];
      if (!startsNumber(text, found.index)) {
        continue; /* part of a word or an id: leave it in the plain text */
      }
      if (found.index > last) node.appendChild(document.createTextNode(text.slice(last, found.index)));
      node.appendChild(el("span", "num", value));
      last = found.index + value.length;
    }
    if (last < text.length) node.appendChild(document.createTextNode(text.slice(last)));
  }

  function addMeta(box, parts) {
    var meta = el("div", "card-meta");
    parts.forEach(function (part) {
      if (!part) return;
      if (meta.childNodes.length) meta.appendChild(el("span", "sep", "·"));
      if (part.code) meta.appendChild(el("code", "badge", part.code));
      else meta.appendChild(el("span", null, part.text));
    });
    box.appendChild(meta);
  }

  function addTrace(box, trace) {
    var steps = Array.isArray(trace) ? trace : [];
    var foot = el("div", "card-foot");
    var toggle = el("button", "trace-toggle");
    toggle.type = "button";
    toggle.setAttribute("aria-expanded", "false");
    toggle.appendChild(el("span", "arrow", "▶"));
    toggle.appendChild(el("span", null, LABELS.trace + " (" + steps.length + " خطوات)"));
    foot.appendChild(toggle);
    box.appendChild(foot);

    var list = el("ol", "trace-list");
    list.hidden = true;
    steps.forEach(function (step) {
      var li = el("li");
      li.appendChild(el("span", "flag" + (step && step.ok === false ? " bad" : "")));
      var name = (step && STEPS[step.step]) || (step && step.step) || "?";
      li.appendChild(el("span", "step", name + (step && step.round ? " · " + step.round : "")));
      if (step && step.note) li.appendChild(el("span", "note", step.note));
      list.appendChild(li);
    });
    box.appendChild(list);

    toggle.addEventListener("click", function () {
      var open = toggle.getAttribute("aria-expanded") === "true";
      toggle.setAttribute("aria-expanded", open ? "false" : "true");
      list.hidden = open;
      scrollToEnd();
    });
  }

  function userMessage(text) {
    var bubble = el("div", "msg user", text);
    bubble.setAttribute("dir", "auto");
    thread.appendChild(bubble);
    scrollToEnd();
  }

  function loadingCard() {
    var box = card("answer loading", LABELS.thinking);
    var dots = el("div", "dots");
    dots.appendChild(el("span"));
    dots.appendChild(el("span"));
    dots.appendChild(el("span"));
    box.appendChild(dots);
    thread.appendChild(box);
    scrollToEnd();
    return box;
  }

  /* ---------- the three outcomes the pipeline can return, plus an error ---------- */

  function render(result, question) {
    var box;

    if (result.refused) {
      box = card("refusal", LABELS.refusal);
      box.appendChild(cardText(result.answer));
      addMeta(box, [
        result.refusal_reason ? { text: REASONS[result.refusal_reason] || result.refusal_reason } : null,
        result.refusal_reason ? { code: result.refusal_reason } : null,
        { text: LABELS.tokens + ": " + number(result.tokens_used) }
      ]);
    } else if (result.needs_clarification) {
      box = card("clarify", LABELS.clarify);
      box.appendChild(cardText(result.answer));
      addMeta(box, [
        { text: LABELS.noModel },
        { text: LABELS.tokens + ": " + number(result.tokens_used) }
      ]);
    } else {
      box = card("answer", LABELS.answer);
      box.appendChild(cardText(result.answer));
      var cites = Array.isArray(result.citations) ? result.citations : [];
      if (cites.length) {
        var chips = el("div", "card-chips");
        cites.forEach(function (id) {
          chips.appendChild(el("span", "cite", "【" + id + "】"));
        });
        box.appendChild(chips);
      }
      addMeta(box, [
        { text: LABELS.rounds + ": " + number(result.rounds) },
        { text: LABELS.tokens + ": " + number(result.tokens_used) }
      ]);
    }

    addTrace(box, result.trace);
    thread.appendChild(box);
    scrollToEnd();
  }

  function renderError(message) {
    var box = card("error", LABELS.error);
    box.appendChild(cardText("مش قدرت أوصل للسيرفر أو الرد جه بايظ. جرّب تاني."));
    if (message) addMeta(box, [{ code: String(message) }]);
    thread.appendChild(box);
    scrollToEnd();
  }

  /* ---------- the request ---------- */

  function ask(question) {
    var text = String(question || "").trim();
    if (!text) return;
    startThread();
    userMessage(text);
    input.value = "";
    button.disabled = true;
    var pending = loadingCard();

    fetch("/api/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question: text, project: "askboard" })
    }).then(function (response) {
      return response.json().catch(function () { return { error: "bad response" }; })
        .then(function (body) { return { ok: response.ok, body: body }; });
    }).then(function (outcome) {
      if (pending.parentNode) pending.parentNode.removeChild(pending);
      if (!outcome.ok) {
        renderError(outcome.body && outcome.body.error ? outcome.body.error : "HTTP error");
        return;
      }
      render(outcome.body || {}, text);
    }).catch(function () {
      if (pending.parentNode) pending.parentNode.removeChild(pending);
      renderError("network");
    }).then(function () {
      button.disabled = false;
      input.focus();
    });
  }

  /* ---------- the label and the chips come from the API, not from a guess ---------- */

  /* `egypt_houses` -> `Egypt Houses`: only used when the project file names nothing. */
  function prettyProject(id) {
    return String(id || "").replace(/[_-]+/g, " ").replace(/\b[a-z]/g, function (c) {
      return c.toUpperCase();
    });
  }

  function labelProject(info) {
    var name = info.project_name || prettyProject(info.project);
    if (!name) return;
    if (projectName) projectName.textContent = name;
    if (projectPill && typeof info.cards === "number") projectPill.textContent = "كروت " + info.cards;
  }

  function labelTitle(info) {
    if (!emptyTitle || !info.project_title) return;
    emptyTitle.textContent = LABELS.askPrefix + info.project_title;
  }

  function fillSuggestions(questions) {
    if (!suggestions || !questions || !questions.length) return; /* keep the shipped chips */
    suggestions.textContent = "";
    questions.forEach(function (question) {
      var chip = el("button", "suggestion", String(question));
      chip.type = "button";
      suggestions.appendChild(chip);
    });
  }

  function loadInfo() {
    fetch("/api/info").then(function (response) {
      return response.ok ? response.json() : null;
    }).then(function (info) {
      if (!info) return;
      labelProject(info);
      labelTitle(info);
      fillSuggestions(info.suggestions);
      /* the example in the question box is this project's first question, not a fixed one */
      if (input && info.suggestions && info.suggestions.length) {
        input.placeholder = LABELS.placeholder + info.suggestions[0];
      }
      if (info.model) modelPill.textContent = "الموديل: " + info.model;
    }).catch(function () { /* the page still works with the defaults it shipped with */ });
  }

  /* ---------- wiring ---------- */

  form.addEventListener("submit", function (event) {
    event.preventDefault();
    ask(input.value);
  });

  if (suggestions) {
    suggestions.addEventListener("click", function (event) {
      var chip = event.target.closest(".suggestion");
      if (!chip) return;
      ask(chip.textContent);
    });
  }

  loadInfo();
})();
