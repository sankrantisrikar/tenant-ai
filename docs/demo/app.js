// Every step produces a frame: plain data that says what happened. The page only draws frames.
// Live, a frame comes from real requests. In the replay, it comes from replay.json.

const REPLAY = document.querySelector('meta[name="demo-mode"]').content === "replay";
const TENANTS = ["alder", "birch"];
const NAME = { alder: "Alder", birch: "Birch" };
const OTHER = { alder: "birch", birch: "alder" };
const QUESTION = { alder: "When is the renewal due?", birch: "Who do we contact for the schedule?" };
const FLOOD = 40, STEADY = 8;
const $ = (id) => document.getElementById(id);

let start = null;        // tokens, notes and quota from the server, or from the recording
let recorded = null;     // the recording, in replay mode
let measured = null;     // committed benchmark results
let frame = null;        // what is on screen
const frames = [];       // everything shown so far in the guided demo; the recorder reads it

// --- small helpers ----------------------------------------------------------------------

function el(tag, attributes = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attributes)) {
    if (key === "text") node.textContent = value;
    else if (value !== false && value != null) node.setAttribute(key, value);
  }
  node.append(...children.filter((c) => c != null));
  return node;
}

async function api(path, options = {}) {
  const response = await fetch(path, options);
  if (!response.ok) throw new Error(`${path} answered ${response.status}`);
  return response.json();
}

/** One real request to the service, as a tenant. Refusals are results here, not errors. */
async function send(tenant, path, body, service = "service") {
  const response = await fetch(`${service}${path}`, {
    method: body ? "POST" : "GET",
    headers: { Authorization: `Bearer ${start.tenants[tenant].token}`, "Content-Type": "application/json" },
    body: body && JSON.stringify(body),
  });
  if (response.status >= 500) throw new Error(`the service answered ${response.status}`);
  return { status: response.status, data: await response.json(), id: response.headers.get("X-Request-ID") };
}

// --- actions: each returns the next frame -------------------------------------------------

async function finish(centre, changes = {}) {
  const state = await api("api/state");
  return { quota: state.quota_left, sent: changes.sent ?? frame.sent, answers: changes.answers ?? {}, centre };
}

const addSent = (more) =>
  Object.fromEntries(TENANTS.map((t) => [t, [...frame.sent[t], ...(more[t] ?? [])]]));

async function begin() {
  start = await api("api/start", { method: "POST" });
  frame = { sent: { alder: [], birch: [] } };
  return finish({ kind: "intro" });
}

async function askAs(tenants) {
  const answers = {}, sent = {};
  for (const tenant of tenants) {
    const { status, data } = await send(tenant, "/v1/ask", { question: QUESTION[tenant] });
    sent[tenant] = [status];
    answers[tenant] = status === 200
      ? { question: QUESTION[tenant], text: data.text, hidden: data.masked_counts }
      : { question: QUESTION[tenant], refused: status };
  }
  return finish({ kind: "answers", tenants, answers }, { answers, sent: addSent(sent) });
}

async function peek(tenant, service) {
  const note = start.tenants[OTHER[tenant]].notes[0];
  const { status, id } = await send(tenant, `/v1/documents/${note.id}`, null, service);
  const why = await api(`api/explain/${id}?status=${status}`);
  return finish({ kind: "peek", tenant, note: note.title, status, ...why }, { sent: addSent({ [tenant]: [status] }) });
}

async function flood(tenant) {
  const began = performance.now(), events = [];
  const one = async (who) => {
    const { status } = await send(who, "/v1/ask", { question: QUESTION[who] });
    events.push({ who, status, at: Math.round(performance.now() - began) });
  };
  // The other tenant's requests are spread through the flood, not sent before or after it.
  const jobs = [];
  for (let i = 0; i < FLOOD; i++) {
    jobs.push(one(tenant));
    if (i % (FLOOD / STEADY) === 0) jobs.push(one(OTHER[tenant]));
  }
  await Promise.all(jobs);
  const count = (who, status) => events.filter((e) => e.who === who && e.status === status).length;
  const totals = Object.fromEntries(TENANTS.map((t) => [t, { answered: count(t, 200), refused: count(t, 429) }]));
  const sent = Object.fromEntries(TENANTS.map((t) => [t, events.filter((e) => e.who === t).map((e) => e.status)]));
  return { ...(await finish({ kind: "flood", tenant, totals }, { sent: addSent(sent) })), events };
}

async function openLedger() {
  const state = await api("api/state");
  return finish({ kind: "ledger", ledger: state.ledger });
}

async function openMeasurements() {
  return { ...frame, centre: { kind: "measured" } };
}

// --- the guided demo ----------------------------------------------------------------------

const onPostgres = () => start.database === "postgres";

const STEPS = [
  { run: begin, next: "Ask one question each",
    say: () => ["Two companies share one service",
      "Alder and Birch are invented. Their notes sit in the same tables of the same database."] },
  { run: () => askAs(TENANTS), next: "As Alder, ask for Birch's note",
    say: () => ["Each gets an answer from its own notes",
      "Email addresses were hidden from the model and put back afterwards. The model is an offline stub, not an LLM."] },
  { run: () => peek("alder", "service"), next: "Remove the filter and try again",
    say: () => ["Refused: Birch's note is not Alder's",
      "Alder used the note's real id. The answer is 404, so Alder cannot even tell that the note exists."] },
  { run: () => peek("alder", "service-without-filter"), next: "Flood the service as Alder",
    say: (f) => f.centre.status === 200
      ? ["Leaked: Alder just read Birch's note",
        "Without the filter, SQLite has nothing left to stop it. Run make demo-postgres to see the second layer hold."]
      : ["Refused again, now by the database",
        "This copy of the service has the filter removed, as if a developer forgot it. PostgreSQL still returned nothing."] },
  { run: () => flood("alder"), next: "Open the ledger",
    say: (f) => {
      const { alder, birch } = f.centre.totals;
      return [`Alder ran out of quota. Birch ${birch.refused ? "lost some requests too" : "kept all of its own"}.`,
        `Alder sent ${FLOOD} requests at once and ${alder.refused} were refused. ` +
        `Birch sent ${STEADY} during the flood and ${birch.answered} were answered.`];
    } },
  { run: openLedger, next: "See the measurements",
    say: () => ["Every request is on somebody's bill",
      "Refused requests are recorded too. Cost is an estimate: estimated tokens times placeholder prices."] },
  { run: openMeasurements, next: "Start again",
    say: () => ["What a longer flood costs Birch",
      "From the committed benchmark, not this page. The quota helps when the model is slow. With an instant model " +
      "it did not, because refusing over a thousand requests a second is work too."] },
];

async function show(step) {
  busy(true);
  try {
    const next = REPLAY ? recorded.frames[step] : await STEPS[step].run();
    frames.length = step;
    frames[step] = next;
    frame = next;
    draw(step);
    if (next.events) await playEvents(next);
    $("problem").hidden = true;
  } catch (error) {
    problem(error);
  }
  busy(false);
}

function busy(on) {
  $("next").disabled = on;
  $("next").setAttribute("aria-busy", on);
  if (!REPLAY) for (const control of $("try").elements) control.disabled = on;
}

function problem(error) {
  $("problem").hidden = false;
  $("problem").textContent = REPLAY
    ? `The recording could not be loaded (${error.message}). Reload the page.`
    : `That did not work (${error.message}). Check the terminal that runs the demo, then reload the page.`;
}

// --- drawing ------------------------------------------------------------------------------

function draw(step) {
  const measuredView = frame.centre.kind === "measured";
  $("stage").hidden = measuredView;
  $("measured").hidden = !measuredView;
  $("try").hidden = measuredView;
  if (step != null) {
    const [title, text] = STEPS[step].say(frame);
    $("guide-count").textContent = `Step ${step + 1} of ${STEPS.length}`;
    $("guide-title").textContent = title;
    $("guide-text").textContent = text;
    $("next").textContent = STEPS[step].next;
    $("next").onclick = () => show((step + 1) % STEPS.length);
  }
  if (measuredView) return drawMeasured();
  for (const tenant of TENANTS) drawTenant(tenant);
  $("centre").replaceChildren(...DRAW[frame.centre.kind](frame.centre));
}

function drawTenant(tenant) {
  const { burst, per_minute } = start.quota;
  const left = frame.quota[tenant], answer = frame.answers?.[tenant];
  const parts = [
    el("header", {}, el("h2", { text: NAME[tenant] }), el("code", { text: start.tenants[tenant].id })),
    el("h3", { text: "Quota" }),
    el("p", { class: "quota" }, el("strong", { text: left }), ` of ${burst} requests left`),
    el("meter", { min: 0, max: burst, value: left, "aria-label": `${NAME[tenant]} quota left` }),
    el("p", { class: "small soft", text: `Refills ${per_minute} a minute` }),
    el("h3", { text: "Requests sent" }),
    strip(frame.sent[tenant]),
    el("h3", { text: "Notes" }),
    el("ul", { class: "notes" }, ...start.tenants[tenant].notes.map((n) => el("li", { text: n.title }))),
    answer ? el("div", { class: "answer" }, el("p", { class: "soft", text: answer.question }),
      el("p", { text: answer.text ?? "Refused: over quota." })) : null,
  ];
  $(tenant).replaceChildren(...parts.filter(Boolean));
}

function strip(statuses) {
  if (!statuses.length) return el("p", { class: "small soft", text: "None yet" });
  const ok = statuses.filter((s) => s < 400).length;
  const cells = statuses.map((s) => el("span", { class: s < 400 ? "ok" : "no", text: s < 400 ? "✓" : "✕" }));
  return el("div", {},
    el("div", { class: "strip", "aria-hidden": "true" }, ...cells),
    el("p", { class: "small soft", text: `${ok} answered, ${statuses.length - ok} refused` }));
}

/** Show the flood in the order and at the times the answers really arrived. */
async function playEvents({ events, sent }) {
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const counts = { alder: 0, birch: 0 }, cells = {};
  for (const tenant of TENANTS) {
    cells[tenant] = [...$(tenant).querySelectorAll(".strip span")];
    counts[tenant] = sent[tenant].length - events.filter((e) => e.who === tenant).length;
    cells[tenant].slice(counts[tenant]).forEach((cell) => cell.classList.add("later"));
  }
  const SLOWER = 6; // the real flood is over in a blink
  const began = performance.now();
  for (const { who, at } of events) {
    const wait = at * SLOWER - (performance.now() - began);
    if (wait > 0) await new Promise((done) => setTimeout(done, wait));
    cells[who][counts[who]++].classList.remove("later");
  }
}

const GATES = [
  ["token", "Token", "Says which tenant is calling"],
  ["quota", "Quota", "Each tenant has its own"],
  ["filter", "App filter", "The query asks for this tenant only"],
  ["policy", "Database policy", "PostgreSQL hides other tenants' rows"],
];
const GATE_WORDS = {
  passed: "Passed", stopped: "Stopped here", removed: "Removed for this test",
  "not reached": "Not reached", "also on": "Also on", missing: "SQLite has none", ready: "On",
};

function gates(layers) {
  return el("ol", { class: "gates" }, ...GATES.map(([key, name, purpose]) =>
    el("li", { class: `gate ${layers[key].replace(" ", "-")}` },
      el("span", { class: "gate-name", text: name }),
      el("span", { class: "gate-state", text: GATE_WORDS[layers[key]] }),
      el("span", { class: "small soft", text: purpose }))));
}

const allOn = (word) => ({ token: word, quota: word, filter: word, policy: onPostgres() ? word : "missing" });

const DRAW = {
  intro: () => [el("h2", { text: "Four checks between a request and a note" }), gates(allOn("ready"))],

  answers: ({ tenants, answers }) => {
    const refused = tenants.some((t) => answers[t].refused);
    const hidden = tenants.reduce((sum, t) =>
      sum + Object.values(answers[t].hidden ?? {}).reduce((a, b) => a + b, 0), 0);
    return [
      el("h2", { text: refused ? "Refused: over quota" : "Passed every check" }),
      gates(refused ? { token: "passed", quota: "stopped", filter: "not reached", policy: "not reached" }
        : allOn("passed")),
      refused ? null : el("p", { class: "verdict yes",
        text: `${hidden} sensitive values (emails, phone, card and tax numbers) were hidden from the model.` }),
    ].filter(Boolean);
  },

  peek: ({ tenant, note, status, layers, statement }) => {
    const leaked = status === 200;
    return [
      el("h2", { text: `${NAME[tenant]} asks for “${note}”` }),
      gates(layers),
      el("p", { class: `verdict ${leaked ? "no" : "yes"}`, text: leaked
        ? `Leaked. ${NAME[tenant]} received ${NAME[OTHER[tenant]]}'s note.`
        : `Refused with ${status}. ${NAME[OTHER[tenant]]}'s note stayed private.` }),
      statement && el("div", { class: "evidence" },
        el("h3", { text: "SQL the service sent" }), el("code", { text: statement.sql }),
        el("p", { class: "small", text: `Rows returned: ${statement.rows}` })),
    ].filter(Boolean);
  },

  flood: ({ tenant, totals }) => [
    el("h2", { text: `${NAME[tenant]} sends ${FLOOD} requests at once` }),
    gates({ token: "passed", quota: totals[tenant].refused ? "stopped" : "passed",
      filter: "not reached", policy: "not reached" }),
    el("p", { class: "verdict yes", text:
      `${NAME[tenant]}: ${totals[tenant].answered} answered, ${totals[tenant].refused} refused with 429. ` +
      `${NAME[OTHER[tenant]]}: ${totals[OTHER[tenant]].answered} of ${STEADY} answered.` }),
    el("p", { class: "small soft", text: "The checks above show the refused requests. Playback is slowed down 6 times." }),
  ],

  ledger: ({ ledger }) => [
    el("h2", { text: "Ledger, as the service owner sees it" }),
    el("table", {},
      el("thead", {}, el("tr", {}, el("td"), ...TENANTS.map((t) => el("th", { scope: "col", text: NAME[t] })))),
      el("tbody", {}, ...[
        ["Answered", (l) => l.answered], ["Refused, over quota", (l) => l.over_quota],
        ["Refused, not found", (l) => l.not_found],
        ["Median time in service", (l) => (l.median_ms == null ? "none" : `${l.median_ms} ms`)],
        ["Tokens, estimated", (l) => l.tokens_estimated.toLocaleString("en-US")],
        ["Cost, estimated", (l) => `$${l.cost_estimated.toFixed(6)}`],
      ].map(([label, value]) => el("tr", {}, el("th", { scope: "row", text: label }),
        ...TENANTS.map((t) => el("td", { text: value(ledger[t]) })))))),
    el("p", { class: "small soft", text: "Times exclude model time, because the model is a stub. Prices are placeholders." }),
  ],
};

const CONDITION = { alone: "Birch alone", flood_with_quota: "Alder floods, quota on",
  flood_without_quota: "Alder floods, no quota" };
const SETUP = { "postgres-slow-model": "PostgreSQL, model takes 300 ms (simulated)", postgres: "PostgreSQL, model takes no time",
  sqlite: "SQLite, model takes no time" };

function drawMeasured() {
  if (!measured) {
    $("measured").replaceChildren(el("h2", { text: "No measurements yet" }), el("p", { text: "Run make bench, then reload." }));
    return;
  }
  const kinds = Object.keys(SETUP).filter((k) => measured[k]);
  $("measured").replaceChildren(
    el("h2", { text: "What Birch felt while Alder flooded" }),
    ...kinds.map((kind) => {
      const { conditions } = measured[kind];
      const most = Math.max(...Object.values(conditions).map((c) => c.birch_p95_ms));
      return el("figure", {}, el("figcaption", { text: SETUP[kind] }),
        el("table", {},
          el("thead", {}, el("tr", {}, ...["", "Birch p95", "Birch answered", "Alder answered"].map((h) =>
            el("th", { scope: "col", text: h })))),
          el("tbody", {}, ...Object.keys(CONDITION).map((key) => {
            const c = conditions[key];
            const bar = el("span", { class: "bar", "aria-hidden": "true" });
            bar.style.width = `${(100 * c.birch_p95_ms) / most}%`;
            return el("tr", {}, el("th", { scope: "row", text: CONDITION[key] }),
              el("td", {}, `${c.birch_p95_ms} ms`, bar),
              el("td", { text: `${(100 * c.birch_success_rate).toFixed(1)}%` }),
              el("td", { text: key === "alone" ? "quiet" : `${c.alder_accepted_per_second} of ${c.alder_attempts_per_second} a second` }));
          }))));
    }),
    el("p", { class: "small soft", text: `p95: 95% of Birch's requests were faster. ${measured[kinds[0]].machine}. ` +
      "Clients and service shared the machine. Lower is better." }));
}

// --- start --------------------------------------------------------------------------------

$("try").addEventListener("submit", async (event) => {
  event.preventDefault();
  const tenant = $("who").value;
  const action = { ask: () => askAs([tenant]), peek: () => peek(tenant, "service"), flood: () => flood(tenant) };
  busy(true);
  try {
    frame = await action[event.submitter.value]();
    draw();
    if (frame.events) await playEvents(frame);
  } catch (error) {
    problem(error);
  }
  busy(false);
});

async function open() {
  if (REPLAY) {
    recorded = await api("replay.json");
    start = recorded.start;
    measured = recorded.measured;
    $("replay").hidden = false;
    $("replay").textContent = `Recorded replay. Saved answers from a real run on ${recorded.recorded_at.slice(0, 10)}; no server is running.`;
    for (const control of $("try").elements) control.disabled = true;
    $("try-note").textContent = "Off in the recording. Run make demo to use these.";
  } else {
    measured = (await api("api/measurements")).contention;
  }
  await show(0);
  $("setup").textContent = `${onPostgres() ? "PostgreSQL" : "SQLite"}, stub model, synthetic data`;
}

window.tenantDemo = { recording: () => ({ start, frames, measured }) };
open().catch(problem);
