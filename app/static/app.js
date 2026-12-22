"use strict";
// Model output and uploaded text only ever reach the page through textContent or .value.

const $ = (id) => document.getElementById(id);
const TYPE_NAMES = { mcq: "Multiple choice", fill_blank: "Fill in the blank", matching: "Matching",
  short: "Short", word_problem: "Word problem", long: "Long", proof: "Proof / derivation" };
const state = { config: null, sources: [], pages: [], worksheet: null, busy: false, stop: false };

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

function notice(message, isError = false) {
  const box = $("notice");
  box.hidden = !message;
  box.textContent = message || "";
  box.classList.toggle("error", isError);
}

async function api(path, options = {}) {
  const headers = { "X-Mashq": "1" };
  if (options.json !== undefined) {
    headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(options.json);
  }
  const response = await fetch("api" + path, { ...options, headers });
  if (!response.ok) {
    let detail = `Request failed (${response.status})`;
    let body = {};
    try {
      body = await response.json();
      if (typeof body.detail === "string") detail = body.detail;
      else if (body.detail) detail = body.detail.map((d) => d.msg).join("; ");
    } catch { /* not JSON */ }
    // retry and wait come from the server: whether waiting may help, and for how long.
    throw Object.assign(new Error(detail), { status: response.status, kind: body.kind, retry: !!body.retry, wait: body.wait });
  }
  return options.raw ? response : response.json();
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const MAX_TRIES = 6;

// The first sentence of an error, without the technical details.
function shortReason(error) {
  return error.message.replace(/^.*? failed\. /, "").split(" (Details")[0];
}

// Wait and try again when a model is busy or slow, and say so. Permanent problems fail at once.
async function withRetry(label, action) {
  for (let attempt = 1; ; attempt++) {
    try {
      return await action();
    } catch (error) {
      if (!error.retry || attempt >= MAX_TRIES || state.stop) throw error;
      const wait = Math.min(120, (error.wait || 30) * Math.min(attempt, 3));
      for (let left = wait; left > 0 && !state.stop; left--) {
        notice(`${label}: ${shortReason(error)}\nTrying again in ${left} s (attempt ${attempt + 1} of ${MAX_TRIES}). Press Stop to cancel.`);
        await sleep(1000);
      }
      if (state.stop) throw error;
    }
  }
}

// Ask the teacher. The last button is the way out. Resolves to the number of the button pressed.
function choose(message, buttons) {
  return new Promise((resolve) => {
    const dialog = $("ask");
    $("ask-text").textContent = message;
    $("ask-buttons").replaceChildren(...buttons.map((label, i) => {
      const button = el("button", { textContent: label, className: i === 0 ? "" : "quiet" });
      button.addEventListener("click", () => { dialog.close(); resolve(i); });
      return button;
    }));
    dialog.addEventListener("cancel", () => resolve(buttons.length - 1), { once: true });
    dialog.showModal();
  });
}

function describeRejected(rejected) {
  const parts = Object.entries(rejected || {}).map(([reason, count]) => `${count} ${reason}`);
  return parts.length ? `Not usable: ${parts.join("; ")}.` : "";
}

// Run one slow action at a time and show any error.
async function run(action) {
  if (state.busy) return;
  state.busy = true;
  state.stop = false;
  $("stop").hidden = false;
  document.body.style.cursor = "progress";
  try {
    notice("");
    await action();
  } catch (error) {
    notice(state.stop ? "Stopped." : error.message, true);
  } finally {
    state.busy = false;
    $("stop").hidden = true;
    document.body.style.cursor = "";
  }
}

function show(step) {
  for (const section of $("app").children) section.hidden = section.id !== step;
  for (const button of $("steps").children) button.classList.toggle("current", button.dataset.step === step);
  window.scrollTo(0, 0);
}

/* 1. Upload */

function parseRange(text, max) {
  const chosen = new Set();
  for (const part of text.split(",").map((s) => s.trim()).filter(Boolean)) {
    const match = part.match(/^(\d+)(?:\s*-\s*(\d+))?$/);
    if (!match) throw new Error(`"${part}" is not a page or range. Use e.g. 1-3, 7.`);
    const from = Number(match[1]);
    const to = Number(match[2] || match[1]);
    if (from < 1 || to > max || from > to) throw new Error(`Pages must be between 1 and ${max}.`);
    for (let n = from; n <= to; n++) chosen.add(n);
  }
  return [...chosen].sort((a, b) => a - b);
}

function drawSources() {
  $("sources").replaceChildren(...state.sources.map((source) => {
    const thumbs = el("div", { className: "thumbs" });
    const input = el("input", { value: source.range, inputMode: "text" });
    const drawThumbs = () => {
      let pages = [];
      try { pages = parseRange(source.range, source.page_count); } catch { /* still typing */ }
      thumbs.replaceChildren(...pages.slice(0, 12).map((n) => el("figure", {},
        el("img", { src: `api/sources/${source.id}/pages/${n}/thumbnail`, alt: `Page ${n}` }),
        el("figcaption", { textContent: `p. ${n}` }))));
    };
    input.addEventListener("change", () => { source.range = input.value; drawThumbs(); });
    input.addEventListener("input", () => { source.range = input.value; });
    drawThumbs();
    return el("div", { className: "card" },
      el("strong", { textContent: source.filename }),
      source.page_count > 1 && el("label", {}, `Pages to use (1–${source.page_count}), e.g. 3-5, 8`, input),
      thumbs);
  }));
  $("extract").disabled = !state.sources.length;
}

$("files").addEventListener("change", () => run(async () => {
  const form = new FormData();
  for (const file of $("files").files) form.append("files", file);
  notice("Uploading…");
  const { sources } = await api("/sources", { method: "POST", body: form });
  state.sources = sources.map((s) => ({ ...s, range: s.page_count > 5 ? "1-3" : `1-${s.page_count}` }));
  drawSources();
  notice("");
}));

$("extract").addEventListener("click", () => run(async () => {
  let jobs = state.sources.flatMap((s) => parseRange(s.range, s.page_count).map((n) => [s, n]));
  const limit = state.config.limits.pages_per_read;
  if (!jobs.length) throw new Error("Choose at least one page.");
  if (jobs.length > limit) {
    throw new Error(`You chose ${jobs.length} pages. Choose ${limit} or fewer at a time: shorter runs are quicker to review and less likely to hit model limits. You can read more afterwards.`);
  }
  // A long job is explained first, so the teacher can shorten it.
  const plan = await api("/plan/read", { method: "POST", json: { pages: jobs.length } });
  if (!plan.ok) {
    const pick = await choose(plan.message, [`Read the first ${plan.fit} pages`, `Read all ${jobs.length} anyway`, "Cancel"]);
    if (pick === 2) return;
    if (pick === 0) jobs = jobs.slice(0, plan.fit);
  }
  const parallel = state.config.parallel_pages;
  const results = new Array(jobs.length); // keeps the chosen page order
  const failures = [];
  let next = 0;
  const started = Date.now();
  const progress = () => {
    const done = results.filter(Boolean).length;
    const left = jobs.length - done - failures.length;
    const seconds = done ? ((Date.now() - started) / 1000 / done) * left / parallel : plan.minutes * 60;
    const eta = seconds > 90 ? `about ${Math.round(seconds / 60)} min left` : left ? "under 2 min left" : "";
    notice(`Reading pages: ${done} of ${jobs.length} done${failures.length ? `, ${failures.length} failed` : ""}. ${eta}`);
  };
  const worker = async () => {
    while (next < jobs.length && !state.stop) {
      const index = next++;
      const [source, number] = jobs[index];
      try {
        const page = await withRetry(`Page ${number}`, () => api(`/sources/${source.id}/extract`, { method: "POST", json: { page: number } }));
        results[index] = { ...page, filename: source.filename };
      } catch (error) {
        failures.push({ number, filename: source.filename, error });
      }
      progress();
    }
  };
  progress();
  await Promise.all(Array.from({ length: parallel }, worker));
  const read = results.filter(Boolean);
  // Pages read earlier stay; the new ones replace their old copies.
  const key = (p) => `${p.source_id}:${p.number}`;
  const merged = new Map(state.pages.map((p) => [key(p), p]));
  read.forEach((p) => merged.set(key(p), p));
  state.pages = [...merged.values()].sort((a, b) => a.source_id - b.source_id || a.number - b.number);
  const lines = [];
  if (state.stop) lines.push(`Stopped. ${read.length} page${read.length === 1 ? "" : "s"} read; the rest were not started.`);
  if (failures.length) {
    lines.push(`${failures.length} page${failures.length === 1 ? "" : "s"} could not be read (${failures.map((f) => f.number).join(", ")}): ${shortReason(failures[0].error)}`);
    lines.push("Nothing is lost. Press Read selected pages again to retry only those.");
  }
  if (jobs.length < state.sources.flatMap((s) => parseRange(s.range, s.page_count)).length) {
    lines.push("The rest of the chosen pages were not read. Press Read selected pages again after reviewing these.");
  }
  if (!state.pages.length) throw new Error(lines.join("\n") || "No pages were read.");
  notice(lines.join("\n"), failures.length > 0);
  drawTopics();
  show("content");
}));

/* 2. Content */

function drawTopics() {
  $("topics").replaceChildren(...state.pages.map((page) => {
    const card = el("div", { className: "card" }, el("strong", { textContent: `${page.filename}, page ${page.number}` }));
    if (page.weak_reader) card.append(el("p", { className: "tag mismatch", textContent: "Read by a small model: it can miss exercises or misread letters and numbers. Check every formula against the page image." }));
    if (page.read_by) card.append(el("p", { className: "hint", textContent: `Read by ${page.read_by}${page.seconds != null ? ` in ${page.seconds} s` : ""}. Check it against the page image.` }));
    card.append(el("details", {}, el("summary", { textContent: "Show page image" }),
      el("img", { src: `api/pages/${page.id}/image`, loading: "lazy", alt: "Page" })));
    if (page.unreadable.length) {
      card.append(el("p", { className: "tag mismatch", textContent: "Unreadable: " + page.unreadable.join("; ") }));
    }
    const again = el("button", { className: "quiet", textContent: "Read again" });
    again.addEventListener("click", () => run(async () => {
      if (!confirm("Read this page again? Your edits to it will be replaced.")) return;
      notice(`Reading page ${page.number}…`);
      const fresh = await withRetry(`Page ${page.number}`, () => api(`/sources/${page.source_id}/extract`,
        { method: "POST", json: { page: page.number, force: true } }));
      Object.assign(page, fresh);
      notice("");
      drawTopics();
    }));
    card.append(again);
    if (!page.topics.length) card.append(el("p", { textContent: "No maths topics found on this page." }));
    page.topics.forEach((topic, index) => {
      topic.selected ??= true;
      const check = el("input", { type: "checkbox", checked: topic.selected });
      check.addEventListener("change", () => { topic.selected = check.checked; });
      const plain = topic.markdown.replace(/&nbsp;/g, " ").replace(/^#{1,6}\s+/gm, "").replace(/\*\*(.+?)\*\*/g, "$1");
      const preview = el("div", { className: "pre", textContent: plain });
      typeset(preview);
      const title = el("input", { value: topic.title });
      const body = el("textarea", { value: topic.markdown, rows: 10 });
      const save = el("button", { className: "quiet", textContent: "Save changes" });
      save.addEventListener("click", () => run(async () => {
        const topics = page.topics.map((t, i) => i === index
          ? { title: title.value, markdown: body.value } : { title: t.title, markdown: t.markdown });
        await api(`/pages/${page.id}`, { method: "PATCH", json: { topics } });
        Object.assign(topic, topics[index]);
        drawTopics();
      }));
      card.append(el("label", {}, check, topic.title), preview,
        el("details", {}, el("summary", { textContent: "Edit" }), title, body, save));
    });
    return card;
  }));
}

function selectedTopics() {
  return state.pages.flatMap((page) => page.topics
    .map((topic, index) => ({ page_id: page.id, index, selected: topic.selected }))
    .filter((t) => t.selected).map(({ page_id, index }) => ({ page_id, index })));
}

$("to-settings").addEventListener("click", () => {
  if (!selectedTopics().length) return notice("Tick at least one topic.", true);
  notice("");
  show("settings");
  updateEstimate();
});

/* 3. Settings */

function band() {
  return state.config.bands.find((b) => b.grades.includes(Number($("grade").value)));
}

function drawTypes() {
  const quiz = $("mode").value === "quiz";
  $("types").replaceChildren(...band().types.map((type) => {
    const checked = quiz ? !["long", "proof", "word_problem", "matching"].includes(type) : true;
    return el("label", {}, el("input", { type: "checkbox", value: type, checked }), TYPE_NAMES[type]);
  }));
}

function settings() {
  return {
    grade: Number($("grade").value),
    counts: Object.fromEntries(["easy", "medium", "hard"].map((k) => [k, Number($(k).value) || 0])),
    types: [...$("types").querySelectorAll("input:checked")].map((i) => i.value),
  };
}

async function updateEstimate() {
  const body = settings();
  $("estimate").textContent = "–";
  if (!body.types.length) return;
  try {
    const { minutes } = await api("/estimate", { method: "POST", json: body });
    $("estimate").textContent = `about ${minutes} minutes`;
  } catch { /* invalid numbers while typing */ }
}

$("grade").addEventListener("change", drawTypes);
$("mode").addEventListener("change", drawTypes);
$("settings").addEventListener("input", updateEstimate);
$("settings").addEventListener("change", updateEstimate);

$("generate").addEventListener("click", () => run(async () => {
  const body = { ...settings(), title: $("title").value, mode: $("mode").value, topics: selectedTopics() };
  const sheets = Number($("sheets").value);
  const limits = state.config.limits;
  if (!body.topics.length) throw new Error("Choose topics in step 2 first.");
  if (!body.types.length) throw new Error("Tick at least one question type.");
  if (!Number.isInteger(sheets) || sheets < 1 || sheets > limits.sheets) throw new Error(`Choose 1 to ${limits.sheets} sheets.`);
  const total = body.counts.easy + body.counts.medium + body.counts.hard;
  if (total < 1 || total > limits.questions) throw new Error(`Ask for between 1 and ${limits.questions} questions per sheet.`);
  // Check the plan against the book before asking any model.
  const plan = await api("/plan/worksheet", { method: "POST", json: body });
  if (!plan.ok) throw new Error(plan.warnings.join(" "));
  if (plan.warnings.length || total * sheets > limits.big_sheet) {
    const notes = plan.warnings.length ? plan.warnings : [`${total * sheets} questions in all will take a few minutes.`];
    if (await choose(notes.join("\n\n"), ["Continue", "Change the settings"]) === 1) return;
  }
  const name = (n) => (sheets > 1 ? `sheet ${n} of ${sheets}` : "the questions");
  const summaries = [];
  let first = null;
  for (let n = 1; n <= sheets && !state.stop; n++) {
    notice(`Writing ${name(n)}…`);
    let sheet = await withRetry(`Writing ${name(n)}`, () => n === 1
      ? api("/worksheets", { method: "POST", json: body })
      : api(`/worksheets/${first.id}/variant`, { method: "POST" }));
    first ??= sheet;
    openWorksheet(sheet);
    sheet = await fillMissing(sheet, name(n));
    const check = await checkUnchecked();
    summaries.push([sheets > 1 ? `Sheet ${n}:` : "", `${state.worksheet.questions.length} questions.`, check,
      state.worksheet.shortfallNote].filter(Boolean).join(" "));
  }
  if (sheets > 1) openWorksheet(await api(`/worksheets/${first.id}`));
  notice(summaries.join("\n"), summaries.some((t) => /could not|failed/.test(t)));
}));

// If fewer questions came back than were asked for, write the rest (twice at most) and say what went wrong.
async function fillMissing(sheet, name) {
  let reason = describeRejected(sheet.report.rejected);
  for (let round = 1; round <= 2 && sheet.shortfall > 0 && !state.stop; round++) {
    notice(`Only ${sheet.questions.length} of ${sheet.report.asked} questions came back usable. Writing the missing ${sheet.shortfall} (try ${round} of 2)…`);
    try {
      sheet = await withRetry(`Writing the missing questions for ${name}`, () => api(`/worksheets/${sheet.id}/fill`, { method: "POST" }));
      reason = describeRejected(sheet.report.rejected) || reason;
    } catch (error) {
      reason = shortReason(error);
      break;
    }
    openWorksheet(sheet);
  }
  const want = sumCounts(sheet.requested.counts);
  sheet.shortfallNote = sheet.questions.length < want
    ? `${want - sheet.questions.length} of ${want} questions could not be written. ${reason} Press "Write missing questions" to try again, or ask for fewer.` : "";
  state.worksheet.shortfallNote = sheet.shortfallNote;
  return sheet;
}

const sumCounts = (counts) => counts.easy + counts.medium + counts.hard;

/* 4. Review */

function openWorksheet(worksheet) {
  state.worksheet = worksheet;
  drawReview();
  show("review");
}

async function reload() {
  state.worksheet = await api(`/worksheets/${state.worksheet.id}`);
  drawReview();
}

async function checkUnchecked() {
  const pending = state.worksheet.questions.filter((q) => q.check_status === "unchecked").length;
  if (!pending) return "";
  notice(`Checking ${pending} answer${pending === 1 ? "" : "s"}…`);
  try {
    const keep = state.worksheet.shortfallNote;
    state.worksheet = await withRetry("Checking the answers", () => api(`/worksheets/${state.worksheet.id}/verify`, { method: "POST" }));
    state.worksheet.shortfallNote = keep;
  } catch (error) {
    drawReview();
    return `The answers could not be checked (${shortReason(error)}). The questions are saved. Press "Check unchecked" to try again.`;
  }
  drawReview();
  const count = (status) => state.worksheet.questions.filter((q) => q.check_status === status).length;
  const parts = [`${count("verified")} verified`];
  if (count("manual")) parts.push(`${count("manual")} need your check`);
  if (count("mismatch")) parts.push(`${count("mismatch")} look wrong (read them first)`);
  if (count("unchecked")) parts.push(`${count("unchecked")} not checked yet`);
  return `Checked: ${parts.join(", ")}.`;
}

function drawReview() {
  const w = state.worksheet;
  const approved = w.questions.filter((q) => q.approved).length;
  $("summary").replaceChildren(
    el("h2", { textContent: w.title }),
    el("p", { textContent: `Grade ${w.grade} ${w.mode} · ${w.questions.length} questions · ${approved} approved · about ${w.estimated_minutes} minutes` }));
  $("set-switch").replaceChildren(...(w.set.length > 1 ? w.set.map((member) => {
    const node = el("button", { textContent: `Set ${member.label}`, className: member.id === w.id ? "" : "quiet" });
    node.addEventListener("click", () => run(async () => openWorksheet(await api(`/worksheets/${member.id}`))));
    return node;
  }) : []));
  const missing = w.requested?.counts ? sumCounts(w.requested.counts) - w.questions.length : 0;
  $("fill-missing").hidden = missing <= 0;
  $("fill-missing").textContent = `Write ${missing} missing question${missing === 1 ? "" : "s"}`;
  $("preview-button").disabled = !w.questions.length;
  $("download-student").textContent = `Download ${w.mode}`;
  $("download-student").disabled = $("download-key").disabled = !approved;
  $("questions").replaceChildren(...w.questions.map(questionCard));
}

function matchingAnswer(q) {
  return q.pairs.map((p) => `${p.left} → ${p.right}`).join("\n");
}

function questionCard(q, index) {
  const card = el("div", { className: "card" + (q.approved ? " approved" : "") });
  const view = el("div");
  view.append(el("div", { className: "pre", textContent: `${index + 1}. ${q.text}` }));
  if (q.has_image) view.append(el("img", { src: `api/questions/${q.id}/image?v=${Date.now()}`, alt: "Figure" }));
  q.options.forEach((option, i) => view.append(el("div", { textContent: `${i === q.correct_option ? "✔" : "○"} (${"ABCDEF"[i]}) ${option}` })));
  view.append(el("div", { className: "pre", textContent: q.type === "matching" ? matchingAnswer(q) : `Answer: ${q.answer}` }));
  if (q.solution_steps.length) {
    view.append(el("details", {}, el("summary", { textContent: "Solution" }),
      el("ol", {}, ...q.solution_steps.map((s) => el("li", { textContent: s })))));
  }
  typeset(view);

  const button = (label, action, quiet = true) => {
    const node = el("button", { textContent: label, className: quiet ? "quiet" : "" });
    node.addEventListener("click", () => run(action));
    return node;
  };
  const actions = el("div", { className: "row" },
    button(q.approved ? "Approved ✔" : "Approve", async () => {
      await api(`/questions/${q.id}`, { method: "PATCH", json: { approved: !q.approved } });
      await reload();
    }, !q.approved),
    button("Edit", async () => card.replaceChildren(editForm(q))),
    button("Regenerate", async () => {
      notice("Writing a replacement…");
      await withRetry("Writing a replacement", () => api(`/questions/${q.id}/regenerate`, { method: "POST" }));
      await reload();
      notice(await checkUnchecked());
    }),
    state.worksheet.pages.length > 0 && button(q.has_image ? "Remove figure" : "Add figure", async () => {
      if (!q.has_image) return openCrop(q);
      await api(`/questions/${q.id}`, { method: "PATCH", json: { remove_image: true } });
      await reload();
    }),
    button("Delete", async () => {
      if (!confirm("Delete this question?")) return;
      await api(`/questions/${q.id}`, { method: "DELETE" });
      await reload();
    }));

  card.append(el("div", { className: "tags" },
    el("span", { className: `tag ${q.check_status}`, textContent: q.check_status === "manual" ? "manual check" : q.check_status }),
    el("span", { className: "tag", textContent: TYPE_NAMES[q.type] }),
    el("span", { className: "tag", textContent: q.difficulty }),
    q.source_page && el("span", { className: "tag", textContent: `page ${q.source_page}` }),
    q.topic && el("span", { className: "tag", textContent: `exercise ${q.topic}` })),
    view,
    q.check_note && el("p", { className: "hint pre", textContent: q.check_note }),
    actions);
  return card;
}

function editForm(q) {
  const area = (value, rows) => el("textarea", { value, rows });
  const text = area(q.text, 4);
  const answer = area(q.answer, 2);
  const steps = area(q.solution_steps.join("\n"), 4);
  const marks = el("input", { type: "number", min: 0, max: 100, value: q.marks });
  const options = q.options.map((o) => el("input", { value: o }));
  const correct = el("select", {}, ...q.options.map((_, i) => el("option", { value: i, textContent: "ABCDEF"[i] })));
  if (q.type === "mcq") correct.value = q.correct_option;
  const pairs = area(q.pairs.map((p) => `${p.left} = ${p.right}`).join("\n"), 5);

  const save = el("button", { textContent: "Save" });
  save.addEventListener("click", () => run(async () => {
    const body = { text: text.value, marks: Number(marks.value),
      solution_steps: steps.value.split("\n").filter((s) => s.trim()) };
    if (q.type === "mcq") {
      body.options = options.map((o) => o.value);
      body.correct_option = Number(correct.value);
    } else if (q.type === "matching") {
      body.pairs = pairs.value.split("\n").filter((l) => l.trim()).map((line) => {
        const at = line.lastIndexOf(" = ");
        if (at < 0) throw new Error("Write each pair as: left = right");
        return { left: line.slice(0, at).trim(), right: line.slice(at + 3).trim() };
      });
    } else {
      body.answer = answer.value;
    }
    await api(`/questions/${q.id}`, { method: "PATCH", json: body });
    await reload();
  }));
  const cancel = el("button", { textContent: "Cancel", className: "quiet" });
  cancel.addEventListener("click", drawReview);

  return el("div", {},
    el("label", {}, "Question", text),
    ...(q.type === "mcq" ? [...options.map((o, i) => el("label", {}, `Option ${"ABCDEF"[i]}`, o)), el("label", {}, "Correct option", correct)] : []),
    q.type === "matching" && el("label", {}, "Correct pairs, one per line: left = right", pairs),
    !["mcq", "matching"].includes(q.type) && el("label", {}, "Answer", answer),
    el("label", {}, "Solution steps, one per line", steps),
    el("label", {}, "Marks", marks),
    el("div", { className: "row" }, save, cancel));
}

$("approve-all").addEventListener("click", () => run(async () => {
  const ready = state.worksheet.questions.filter((q) => q.check_status === "verified" && !q.approved);
  if (!ready.length) throw new Error("No unapproved verified questions.");
  for (const q of ready) await api(`/questions/${q.id}`, { method: "PATCH", json: { approved: true } });
  await reload();
}));
$("check-rest").addEventListener("click", () => run(async () => notice(await checkUnchecked())));
$("fill-missing").addEventListener("click", () => run(async () => {
  const w = state.worksheet;
  notice("Writing the missing questions…");
  let sheet = await withRetry("Writing the missing questions", () => api(`/worksheets/${w.id}/fill`, { method: "POST" }));
  openWorksheet(sheet);
  sheet = await fillMissing(sheet, "this sheet");
  notice([await checkUnchecked(), sheet.shortfallNote || "All the requested questions are here."].filter(Boolean).join("\n"));
}));

async function download(id, kind) {
  notice("Making the PDF…");
  const response = await api(`/worksheets/${id}/pdf?kind=${kind}`, { raw: true });
  const name = response.headers.get("Content-Disposition").match(/filename="([^"]+)"/)[1];
  const url = URL.createObjectURL(await response.blob());
  el("a", { href: url, download: name }).click();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
  notice("");
}
$("download-student").addEventListener("click", () => run(() => download(state.worksheet.id, "student")));
$("download-key").addEventListener("click", () => run(() => download(state.worksheet.id, "key")));

/* Preview */

async function showPreview(kind) {
  notice("Making the preview…");
  const result = await api(`/worksheets/${state.worksheet.id}/preview?kind=${kind}`);
  notice("");
  $("preview-student").classList.toggle("quiet", kind !== "student");
  $("preview-key").classList.toggle("quiet", kind !== "key");
  $("preview-note").textContent = result.draft
    ? "Draft: nothing is approved yet, so every question is shown."
    : `Showing the ${result.shown} approved of ${result.total} questions, as they will download.`;
  $("preview-pages").replaceChildren(...result.pages.map((src, i) => el("img", { src, alt: `Page ${i + 1}` })));
  if (!$("preview").open) $("preview").showModal();
}
$("preview-button").addEventListener("click", () => run(() => showPreview("student")));
$("preview-student").addEventListener("click", () => run(() => showPreview("student")));
$("preview-key").addEventListener("click", () => run(() => showPreview("key")));
$("preview-close").addEventListener("click", () => $("preview").close());

/* Figure cropping */

const crop = { question: null, start: null, box: null };

function openCrop(question) {
  crop.question = question;
  $("crop-page").replaceChildren(...state.worksheet.pages.map(([id, number]) =>
    el("option", { value: id, textContent: `Page ${number}` })));
  loadCropPage();
  $("crop").showModal();
}

function loadCropPage() {
  crop.box = null;
  $("crop-box").hidden = true;
  $("crop-save").disabled = true;
  $("crop-image").src = `api/pages/${$("crop-page").value}/image`;
}

function cropPoint(event) {
  const rect = $("crop-image").getBoundingClientRect();
  const clamp = (v) => Math.min(1, Math.max(0, v));
  return { x: clamp((event.clientX - rect.left) / rect.width), y: clamp((event.clientY - rect.top) / rect.height) };
}

$("crop-page").addEventListener("change", loadCropPage);
$("crop-area").addEventListener("pointerdown", (event) => {
  crop.start = cropPoint(event);
  $("crop-area").setPointerCapture(event.pointerId);
});
$("crop-area").addEventListener("pointermove", (event) => {
  if (!crop.start) return;
  const now = cropPoint(event);
  const box = { x: Math.min(now.x, crop.start.x), y: Math.min(now.y, crop.start.y),
    width: Math.abs(now.x - crop.start.x), height: Math.abs(now.y - crop.start.y) };
  crop.box = box;
  Object.assign($("crop-box").style, { left: `${box.x * 100}%`, top: `${box.y * 100}%`,
    width: `${box.width * 100}%`, height: `${box.height * 100}%` });
  $("crop-box").hidden = false;
  $("crop-save").disabled = !(box.width > 0.02 && box.height > 0.02);
});
$("crop-area").addEventListener("pointerup", () => { crop.start = null; });
$("crop-cancel").addEventListener("click", () => $("crop").close());
$("crop-save").addEventListener("click", () => run(async () => {
  await api(`/questions/${crop.question.id}/image`, { method: "POST",
    json: { page_id: Number($("crop-page").value), ...crop.box } });
  $("crop").close();
  await reload();
}));

/* History and navigation */

$("history-button").addEventListener("click", () => run(async () => {
  const { worksheets } = await api("/worksheets");
  $("history-list").replaceChildren(...(worksheets.length ? worksheets.map((w) => {
    const action = (label, handler, disabled = false) => {
      const node = el("button", { textContent: label, className: "quiet", disabled });
      node.addEventListener("click", () => run(handler));
      return node;
    };
    const card = el("div", { className: "card" },
      el("strong", { textContent: w.title }),
      el("div", { className: "hint", textContent: `Grade ${w.grade} ${w.mode} · ${w.approved_count}/${w.questions} approved · ${w.created.slice(0, 10)}` }));
    card.append(el("div", { className: "row" },
      action("Open", async () => openWorksheet(await api(`/worksheets/${w.id}`))),
      action("PDF", () => download(w.id, "student"), !w.approved_count),
      action("Answer key", () => download(w.id, "key"), !w.approved_count),
      action("Delete", async () => {
        if (!confirm("Delete this worksheet?")) return;
        await api(`/worksheets/${w.id}`, { method: "DELETE" });
        card.remove();
      })));
    return card;
  }) : [el("p", { textContent: "Nothing yet." })]));
  show("history");
}));

$("steps").addEventListener("click", (event) => {
  const step = event.target.dataset.step;
  if (!step) return;
  if (step === "content" && !state.pages.length) return notice("Upload and read pages first.", true);
  if (step === "settings" && !selectedTopics().length) return notice("Choose content first.", true);
  if (step === "review" && !state.worksheet) return notice("Generate or open a worksheet first.", true);
  notice("");
  show(step);
  if (step === "settings") updateEstimate();
});

async function showStatus() {
  const st = await api("/status");
  const list = (title, items) => [el("h3", { textContent: title }),
    items.length ? el("ol", {}, ...items.map((t) => el("li", { textContent: t }))) : el("p", { className: "problem", textContent: "None set up." })];
  const lim = state.config.limits;
  $("status-body").replaceChildren(
    el("h2", { textContent: "Status" }),
    ...st.problems.map((t) => el("p", { className: "problem", textContent: t })),
    ...list("Reading pages (tried in this order)", st.readers),
    ...list("Writing questions", st.writers),
    ...list("Checking answers", st.checkers),
    el("h3", { textContent: "Speed" }),
    el("p", { textContent: `About ${st.seconds_per_page.local} s a page on this computer, ${st.seconds_per_page.cloud} s a page in the cloud (from recent readings).` }),
    el("h3", { textContent: "Limits" }),
    el("p", { textContent: `${lim.pages_per_read} pages per read, ${lim.questions} questions per sheet, ${lim.sheets} sheets per run, files up to ${lim.upload_mb} MB and ${lim.pages_per_file} pages. See docs/LIMITS.md.` }));
  $("status-dialog").showModal();
}

$("stop").addEventListener("click", () => { state.stop = true; notice("Stopping…"); });
$("status-button").addEventListener("click", () => run(showStatus));
$("status-close").addEventListener("click", () => $("status-dialog").close());

run(async () => {
  state.config = await api("/config");
  $("grade").replaceChildren(...Array.from({ length: 12 }, (_, i) => el("option", { value: i + 1, textContent: i + 1 })));
  $("grade").value = 9;
  drawTypes();
  show("upload");
  if (state.config.provider === "fake") return notice("Demo mode: the content is made up and no model is called.");
  const st = await api("/status");
  if (st.problems.length) notice(`${st.problems.join("\n")}\nPress Status for the details. Fix .env or Ollama and restart before reading pages.`, true);
});
