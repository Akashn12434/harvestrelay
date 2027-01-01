"use strict";

const $ = id => document.getElementById(id);
const text = (id, value) => { $(id).textContent = value; };
const show = (id, visible) => { $(id).hidden = !visible; };
const title = value => value.replace(/[-_]/g, " ").replace(/\b\w/g, c => c.toUpperCase());
const kg = value => value === null ? "—" : value;
const element = (tag, value = "", className = "") => {
  const node = document.createElement(tag);
  node.className = className;
  node.textContent = value;
  return node;
};
function button(label, action, style = "link") {
  const node = element("button", label, style);
  node.type = "button";
  node.onclick = action;
  return node;
}

let current;
let catalog;
let busy = false;
let unsent;
const route = () => "/api/runs/" + encodeURIComponent(current.run_id);

async function request(url, body) {
  const response = await fetch(url, {
    method: body === undefined ? "GET" : "POST",
    headers: {"Content-Type": "application/json"},
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: "no-store"
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(typeof error.detail === "string" ? error.detail : "Check the submitted fields and try again.");
  }
  return response.json();
}

function notice(message, error = false) {
  text("notice", message);
  $("notice").className = error ? "error" : "";
  show("notice", Boolean(message));
}

async function action(label, operation) {
  if (busy) return;
  busy = true;
  notice(label);
  document.body.setAttribute("aria-busy", "true");
  const controls = [...document.querySelectorAll("button:enabled, select:enabled, input:enabled, textarea:enabled")];
  controls.forEach(control => { control.disabled = true; });
  try {
    notice(await operation() || "");
  } catch (error) {
    if ($("new-run").open) text("new-error", error.message);
    else notice(error.message, true);
    if (current) {
      try { render(await request(route())); } catch { /* Keep the last known snapshot visible. */ }
    } else {
      $("empty").replaceChildren(element("h2", "Unable to load runs"), button("Retry", load, "secondary"));
    }
  } finally {
    controls.forEach(control => { control.disabled = false; });
    busy = false;
    document.body.removeAttribute("aria-busy");
    $("approve").disabled = !current?.review || current.approved || current.pending.length > 0 ||
      Object.keys(current.challenges).length > 0 || current.blockers.length > 0;
    $("create").disabled = !catalog;
    $("export").disabled = !current;
    $("grade").disabled = Boolean(current?.pending.length && $("target").value);
  }
}

function fillSelect(id, options, selected) {
  const control = $(id);
  const value = selected ?? control.value;
  control.replaceChildren(...options.map(([key, label]) => new Option(label, key)));
  if (options.some(([key]) => key === value)) control.value = value;
}

async function load() {
  await action("Connecting to Blackboard…", async () => {
    catalog = await request("/api/runs");
    const demo = catalog.mode === "demo";
    text("mode", demo ? "Scripted demo" : "Live AI");
    $("mode").className = "pill " + (demo ? "warning" : "");
    $("mode").title = demo ? "Scripted responses only. No live AI calls." : "OpenAI model calls enabled.";
    show("manifest-label", !demo);
    $("manifest").required = !demo;
    show("examples", demo);
    $("examples").replaceChildren(...catalog.examples.map(example => button(example.label, () => {
      $("sender").value = example.sender;
      $("message").value = example.quote;
      $("message").focus();
    }, "example")));
    fillSelect("runs", catalog.runs.map(run => [run.blackboard_id, run.blackboard_id]));
    if (!catalog.runs.length) {
      $("empty").replaceChildren(element("h2", "No delivery runs yet"), element("p", "Create a run to import a delivery manifest."));
      return;
    }
    const saved = sessionStorage.getItem("harvestrelay-" + catalog.mode);
    if (catalog.runs.some(run => run.blackboard_id === saved)) $("runs").value = saved;
    render(await request("/api/runs/" + encodeURIComponent($("runs").value)));
  });
}

function render(data) {
  if (current?.run_id !== data.run_id) {
    $("message").value = "";
    unsent = null;
  }
  current = data;
  sessionStorage.setItem("harvestrelay-" + data.mode, data.run_id);
  if (![...$("runs").options].some(opt => opt.value === data.run_id)) {
    $("runs").add(new Option(data.run_id, data.run_id));
  }
  $("runs").value = data.run_id;
  show("runs", true);
  show("board-tools", true);
  show("workbench", true);
  show("empty", false);
  text("date", new Date(data.delivery_date + "T12:00:00").toLocaleDateString("en-US", {
    month: "short", day: "numeric", year: "numeric"
  }));
  text("revision", "Revision " + data.revision);
  renderMetrics(data);
  renderBuyers(data);
  renderReview(data);
  renderIntake(data);
  renderHistory(data);
}

function renderMetrics(data) {
  for (const [key, value] of Object.entries(data.metrics)) text(key, kg(value));
  const {ordered, fulfilled, unused} = data.metrics;
  const percent = ordered && fulfilled !== null ? Math.round(fulfilled / ordered * 100) : 0;
  $("progress").style.width = percent + "%";
  text("percent", fulfilled === null ? "Awaiting a plan" : percent + "% of demand");
  text("order-count", data.buyers.length + (data.buyers.length === 1 ? " confirmed order" : " confirmed orders"));
  const short = data.buyers.filter(buyer => buyer.unmet > 0).length;
  text("short-count", fulfilled === null ? "Pending review" : short ? short + (short === 1 ? " order affected" : " orders affected") : "All orders covered");
  text("unused-info", unused === null ? "Awaiting a plan" : unused ? "Available after allocation" : "All stock allocated");
  $("unused-info").title = data.unused_stock.map(item => item.reason).join(" ");
}

function inspect(heading, ids, description = "") {
  text("inspection-title", heading);
  const body = $("inspection-body");
  body.replaceChildren();
  if (description) body.append(element("p", description));
  for (const id of ids) {
    const item = current.evidence[id];
    if (!item) continue;
    const row = element("article");
    row.append(element("strong", item.label), element("p", id + " · " + title(item.status)));
    if (item.quote) row.append(element("blockquote", item.quote));
    if (item.source) row.append(element("p", "Source " + item.source));
    body.append(row);
  }
  $("inspection").showModal();
}

function renderBuyers(data) {
  const rows = [];
  const rules = [];
  for (const buyer of data.buyers) {
    const row = element("tr");
    const name = title(buyer.buyer);
    const details = button(name, () => {
      const decision = data.history.find(item => item.id === data.decision_id);
      inspect(name, decision?.basis || [], buyer.reason || "This order is fully covered.");
    }, "buyer");
    details.prepend(element("span", name.split(" ").map(word => word[0]).join("").slice(0, 2), "initials"));
    const cell = element("td");
    cell.append(details);
    row.append(cell);
    for (const key of ["ordered", "packed", "standard", "substitute", "unmet"]) {
      const value = buyer[key];
      const style = !value ? "zero" : key === "unmet" ? "short" : "";
      const quantity = element("td", kg(value), style);
      quantity.dataset.label = title(key);
      row.append(quantity);
    }
    rows.push(row);
    const rule = element("div", "", "restriction");
    rule.append(element("strong", name), element("span", buyer.limit ? "Up to " + buyer.limit + " kg small" : "Standard only"));
    rules.push(rule);
  }
  $("allocations").replaceChildren(...rows);
  $("restrictions").replaceChildren(...rules);
}

function renderReview(data) {
  const challenges = Object.entries(data.challenges);
  const blocked = data.blockers.length || challenges.length;
  const status = data.approved ? "Approved" : blocked ? "Blocked" : data.review ? "Ready for approval" : "Review pending";
  text("status", status);
  $("status").className = "pill " + (blocked ? "danger" : data.review ? "" : "warning");
  text("review-label", challenges.length ? "Review challenged" : data.blockers.length ? "Action required" :
    data.review ? (data.mode === "demo" ? "Scripted review passed" : "Independent review passed") : "Awaiting review");
  text("review-text", data.blockers.join(" ") || (challenges.length ? "Resolve the challenge before approval." :
    data.approved ? "Coordinator approval saved to Blackboard." : data.review?.reason || "Retry review to continue."));
  text("approve", data.approved ? "Approved" : "Approve plan");
  show("review", !blocked && !data.review);
  show("challenges", challenges.length);
  $("challenges").replaceChildren(...challenges.map(([id, reason]) => {
    const form = element("form");
    const input = element("input");
    input.required = true;
    input.placeholder = "Coordinator explanation";
    input.setAttribute("aria-label", "Resolution for " + id);
    const resolve = element("button", "Resolve and review", "primary");
    form.append(element("strong", "Challenge " + id), element("p", reason), input, resolve);
    form.onsubmit = event => {
      event.preventDefault();
      update("/challenges/" + encodeURIComponent(id) + "/resolve", {reason: input.value}, "Reviewing resolution…");
    };
    return form;
  }));
}

function renderIntake(data) {
  const pending = data.pending[0];
  show("message-form", !pending);
  show("pending", Boolean(pending));
  const buyers = data.buyers.map(buyer => [buyer.buyer, title(buyer.buyer)]);
  fillSelect("sender", [...data.growers.map(id => [id, "Grower " + id]), ...buyers]);
  if (!pending) return;
  const question = data.clarifications[pending.source_id];
  text("pending-label", question ? "Clarification needed" : "Intake interrupted");
  text("pending-quote", pending.quote);
  text("pending-reason", question || "The original message is saved. Retry the same update.");
  show("confirmation", Boolean(question));
  show("retry", !question);
  const orders = data.buyers.filter(buyer => buyer.buyer === pending.sender);
  fillSelect("target", orders.length ? orders.map(buyer => [buyer.order_id, title(buyer.buyer)]) :
    [["", "Grower " + pending.sender]]);
  $("target").required = orders.length > 0;
  $("grade").disabled = orders.length > 0;
  $("grade").value = orders.length ? "small" : "standard";
  $("quantity").value = "";
}

function renderHistory(data) {
  text("decision-count", data.history.length + (data.history.length === 1 ? " decision" : " decisions"));
  $("history").replaceChildren(...data.history.map((decision, index) => {
    const row = element("div", "", "history-item");
    const description = element("div");
    const active = decision.id === data.decision_id;
    const label = active && data.approved ? "Approved" : active && decision.status === "active" ?
      (data.history.length > 1 ? "Revised" : "Proposed") : title(decision.status);
    description.append(element("strong", "Decision " + decision.id),
      element("span", label, "pill " + (active ? "" : "warning")));
    const cause = data.evidence[decision.reopened_by];
    const summary = decision.fulfilled + " kg fulfilled" + (cause ? " · " + cause.label + " withdrawn" : "");
    description.append(element("p", summary));
    const details = decision.orders.map(order => title(order.id) + " " + order.fulfilled + " kg").join(" · ");
    row.append(description, button("View evidence", () => inspect("Decision " + decision.id, decision.basis, details)));
    return row;
  }));
  if (!data.history.length) $("history").append(element("p", "No allocation decisions yet.", "hint"));
  const entries = Object.values(data.evidence).filter(item => item.kind !== "run").reverse();
  text("source-count", entries.length);
  $("evidence").replaceChildren(...entries.map(item => {
    const row = element("div", "", "source-row");
    row.append(element("span", item.label), button("Inspect", () => inspect("Record " + item.id, [item.id])));
    return row;
  }));
}

function update(path, body, label, success = "") {
  return action(label, async () => {
    const data = await request(route() + path, body);
    render(data);
    if (path === "/messages") {
      $("message").value = "";
      unsent = null;
    }
    return success;
  });
}

$("runs").onchange = () => action("Loading delivery run…", async () => {
  render(await request("/api/runs/" + encodeURIComponent($("runs").value)));
});
$("message-form").onsubmit = event => {
  event.preventDefault();
  const quote = $("message").value.trim();
  if (!quote) return notice("Enter a message before processing.", true);
  const sender = $("sender").value;
  if (!unsent || unsent.quote !== quote || unsent.sender !== sender) {
    unsent = {source_id: crypto.randomUUID(), timestamp: new Date().toISOString(), sender, quote};
  }
  update("/messages", unsent, "Processing message and checking allocation…");
};
$("confirmation").onsubmit = event => {
  event.preventDefault();
  const order = $("target").value;
  update("/clarifications/" + encodeURIComponent(current.pending[0].source_id), {
    action: order ? "restriction" : "stock", grade: $("grade").value,
    order_id: order || null, kg: Number($("quantity").value), reason: "Coordinator confirmed the update."
  }, "Confirming the update…");
};
$("retry").onclick = () => update("/messages", current.pending[0], "Retrying intake…");
$("review").onclick = () => update("/review", {}, "Reviewing evidence…");
$("recover").onclick = () => update("/recover", {}, "Starting a fresh Blackboard session…",
  "Recovered from Blackboard. The new session read the saved evidence and decisions.");
$("approve").onclick = () => update("/approve", {revision: current.revision}, "Validating and approving…");
$("export").onclick = () => action("Preparing Blackboard evidence…", async () => {
  const response = await fetch(route() + "/export", {cache: "no-store"});
  if (!response.ok) throw new Error("Unable to export this board.");
  const link = element("a");
  link.href = URL.createObjectURL(await response.blob());
  link.download = response.headers.get("Content-Disposition").split('"')[1];
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  return "Export ready. The ZIP includes the Blackboard report and revision receipts.";
});
$("create").onclick = () => {
  $("new-form").reset();
  text("new-error", "");
  const demo = catalog.mode === "demo";
  text("new-hint", demo ? "Starts a fresh tomato scenario with three buyers and two growers." :
    "Choose a JSON delivery manifest with matching run and board IDs.");
  $("run-id").value = demo ? "tomatoes-" + crypto.randomUUID().slice(0, 8) : "";
  $("delivery-date").value = current?.delivery_date || new Date().toISOString().slice(0, 10);
  $("new-run").showModal();
};
$("new-form").onsubmit = event => {
  event.preventDefault();
  action("Creating delivery run…", async () => {
    const body = {run_id: $("run-id").value, delivery_date: $("delivery-date").value};
    if (catalog.mode === "live") {
      body.delivery_run = JSON.parse(await $("manifest").files[0].text());
      body.delivery_run.delivery_date = body.delivery_date;
    }
    render(await request("/api/runs", body));
    $("new-run").close();
  });
};
document.querySelectorAll("dialog .close").forEach(close => {
  close.onclick = () => close.closest("dialog").close();
});
load();
