"use strict";

const el = (id) => document.getElementById(id);
const short = (value) => value ? value.slice(0, 10) + "…" + value.slice(-5) : "—";
const pretty = (obj) => JSON.stringify(obj, null, 2);
const phaseNames = {review: "Review", ready: "Ready", delivering: "In flight", done: "Recorded", rejected: "Rejected"};
const eventNames = {draft:"Drafted", revise:"Revised", approve:"Approved", reject:"Rejected", claim:"Leased",
  reclaim:"Reclaimed", defer:"Deferred", ack:"Recorded"};
let current = null;
let syncedAt = 0;
let working = false;

async function api(path, data) {
  const options = data ? {method: "POST", headers: {"Content-Type":"application/json"}, body: JSON.stringify(data)} : {};
  const response = await fetch("/api/runs" + path, options);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "Request failed.");
  return result;
}

function id() {
  return crypto.randomUUID();
}

async function action(task) {
  if (working) return;
  working = true;
  el("error").hidden = true;
  document.querySelectorAll("button, select").forEach(c => {c.disabled = true;});
  try {
    await task();
  } catch (error) {
    el("error").hidden = false;
    el("error").textContent = error.message + " Use ↻ to refresh before retrying.";
  } finally {
    working = false;
    document.querySelectorAll("button, select").forEach(c => {c.disabled = false;});
    el("recent").disabled = !current;
    el("new").disabled = el("start").disabled = !el("scenario").options.length;
    render();
  }
}

async function load(selected) {
  const catalog = await api("");
  const prior = el("scenario").value;
  el("scenario").replaceChildren(...catalog.scenarios.map(s => new Option(s.release, s.id)));
  if (catalog.scenarios.some(s => s.id === prior)) el("scenario").value = prior;
  const rid = selected || catalog.runs[0]?.id;
  current = rid ? await api("/" + rid) : null;
  syncedAt = performance.now();
  const items = catalog.runs.map(r => new Option(r.scenario + " · " + phaseNames[r.phase] + " · " + r.id.slice(0, 6), r.id));
  if (current && !catalog.runs.some(r => r.id === rid)) items.unshift(new Option(rid.slice(0, 8), rid));
  el("recent").replaceChildren(...(items.length ? items : [new Option("None yet", "")]));
  if (current) el("recent").value = rid;
}

function start() {
  return action(async () => {
    const response = await api("", {scenario: el("scenario").value, command_id: id()});
    await load(response.run.id);
  });
}

function decide(choice) {
  return action(async () => {
    const {id: rid, revision, digest} = current;
    await api("/" + rid + "/" + choice, {revision, digest, command_id:id()});
    await load(rid);
  });
}

function step(fault) {
  return action(async () => {
    await api("/" + current.id + "/step", {fault});
    await load(current.id);
  });
}

function button(label, style, callback) {
  const b = document.createElement("button");
  b.textContent = label;
  b.className = style;
  b.onclick = callback;
  el("actions").append(b);
  return b;
}

function actions() {
  if (!current || working) return;
  const {phase, outbox} = current;
  const waitUntil = Math.max(outbox?.lease_until || 0, outbox?.not_before || 0);
  const wait = Math.max(0, Math.ceil(waitUntil - current.now - (performance.now() - syncedAt) / 1000));
  const target = el("actions");
  const key = [current.id, phase, current.revision, wait].join("/");
  if (target.dataset.view === key) return;
  target.dataset.view = key;
  target.replaceChildren();
  const tell = message => {el("intent").textContent = message;};
  if (phase === "review") {
    tell("Your decision is bound to this revision and its content digest. This tool can write only to the local board.");
    button("Approve draft", "primary", () => decide("approve"));
    button(current.proposal.format === "brief" ? "Add detail" : "Make brief", "", () => decide("revise"));
    button("Reject", "", () => decide("reject"));
  } else if (wait) {
    tell(phase === "delivering" ? "The board committed; the interrupted worker cannot confirm it. Its lease must expire first."
      : "The simulated tool was unavailable before sending. Waiting for the retry window.");
    button("Available in " + wait + "s", "", null).disabled = true;
  } else if (phase === "ready") {
    tell("Try the interruption first: the tool commits the note but its acknowledgement never reaches the worker.");
    button("Post & interrupt", "amber", () => step("interrupt"));
    button("Post normally", "", () => step("none"));
    button("Fail before send", "", () => step("transient"));
  } else if (phase === "delivering") {
    tell("The lease expired. The next worker will send the same effect key and recover the existing receipt.");
    button("Recover run →", "primary", () => step("none"));
  } else {
    tell(phase === "done" ? "The checkpoint now contains the board’s receipt. Refresh or restart the server to inspect it later."
      : "This draft was rejected. No effect was queued.");
    button("Prepare another run", "primary", start);
  }
}

function detail(e) {
  const m = e.meta;
  switch (e.event) {
    case "draft": case "revise": return "Revision " + m.revision + " · " + m.proposal.format + " · " + short(m.digest);
    case "approve": return "Approval and outgoing tool call committed together.";
    case "reject": return "Closed without a tool call.";
    case "claim": case "reclaim": return "Attempt " + m.attempt + " · same logical key " + short(m.effect_key);
    case "defer": return "No write. Next retry is time-gated.";
    case "ack": return (m.reused ? "Existing receipt recovered: " : "New receipt saved: ") + short(m.receipt);
    default: return e.before + " → " + e.after;
  }
}

function render() {
  el("empty").hidden = !!current;
  el("workbench").hidden = !current;
  if (!current) return;
  const {phase, id: rid, revision, proposal, digest, outbox, publications, events, journal} = current;
  const text = (name, value) => {el(name).textContent = value;};
  text("phase", phaseNames[phase].toUpperCase());
  el("phase").dataset.phase = phase;
  text("run-id", "RUN / " + rid.slice(0, 8));
  text("proof", "✓ Journal replayed");
  text("revision", "Revision " + revision);
  text("format", proposal.format);
  text("title", proposal.release);
  text("digest", short(digest));
  el("digest").title = digest;
  el("items").replaceChildren(...proposal.items.map(item => {
    const li = document.createElement("li"); li.textContent = item; return li;
  }));
  text("attempts", outbox?.attempts || 0);
  text("posts", publications.length);
  text("acks", Number(!!outbox?.receipt));
  const gap = publications.length && !outbox?.receipt;
  const reused = events.at(-1).meta.reused;
  const obs = el("observation");
  obs.dataset.mode = gap ? "gap" : phase;
  obs.textContent = gap ? "The note is on the board. The worker still lacks a receipt."
    : phase === "done" ? (reused ? "Recovered the original receipt. No duplicate post." : "Board and checkpoint agree.")
    : phase === "rejected" ? "Rejected before dispatch."
    : phase === "ready" ? "A durable outbox entry is ready. The board has not been written."
    : phase === "delivering" ? "A worker has a live delivery lease. Refresh to see the board."
    : "Awaiting approval. No outgoing operation exists.";
  for (const [name, value] of [["key",outbox?.effect_key], ["board-receipt", publications[0]?.receipt],
    ["run-receipt", outbox?.receipt]]) {
    text(name, short(value)); el(name).title = value || "";
  }
  text("payload", pretty(publications));
  text("count", journal.events + " events");
  text("raw", pretty({journal, events}));
  el("events").replaceChildren(...events.map(e => {
    const row = document.createElement("li");
    for (const [cls, value] of [["seq",String(e.seq).padStart(2,"0")], ["event",eventNames[e.event]],
      ["event-detail",detail(e)], ["moment",new Date(e.at * 1000).toISOString().slice(11,19)]]) {
      const node = document.createElement(cls === "event" ? "b" : "span");
      node.className = cls; node.textContent = value; row.append(node);
    }
    row.title = new Date(e.at * 1000).toISOString();
    return row;
  }));
  el("actions").dataset.view = "";
  actions();
}

el("new").onclick = el("start").onclick = start;
el("recent").onchange = () => action(() => load(el("recent").value));
el("reload").onclick = () => action(() => load(current?.id));
setInterval(actions, 250);
action(() => load());
