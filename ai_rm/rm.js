"use strict";

const element = id => document.getElementById(id);
const client = new RMClient();
const safetyClient = new RMClient();
let connection = null;
let session = null;
let generation = 0;
let busy = false;
const values = {topic: ["card", "savings", "deposit"], purpose: ["learning"], discussion_permission: ["granted"]};

function stored(key, value) {
    try {
        if (value === undefined) return sessionStorage.getItem(key);
        if (value === null) sessionStorage.removeItem(key);
        else sessionStorage.setItem(key, value);
    } catch {
        element("connectionStatus").textContent = "Browser session storage unavailable. Reconnect and select your session after reload.";
    }
    return null;
}

function node(tag, text, className) {
    const result = document.createElement(tag);
    if (text !== undefined) result.textContent = text;
    if (className) result.className = className;
    return result;
}

function detail(parent, title, data) {
    const wrapper = node("details");
    wrapper.append(node("summary", title), node("pre", JSON.stringify(data, null, 2)));
    parent.append(wrapper);
}

function button(text, action, disabled = false, className = "secondary") {
    const result = node("button", text, className);
    result.type = "button";
    result.disabled = disabled;
    result.onclick = () => run(action);
    return result;
}

function pending() {
    return Boolean(client.pending || safetyClient.pending);
}

function controls() {
    const customer = connection?.role === "customer";
    const active = session?.status === "ACTIVE" && session.consent;
    const locked = busy || pending();
    const can = event => Boolean(session && session.allowed_events.includes(event));
    element("customerActions").hidden = !customer || !session;
    element("createForm").hidden = !customer;
    element("create").disabled = locked;
    element("refresh").disabled = !session || busy;
    element("refreshInbox").disabled = !connection || busy;
    element("refreshOps").disabled = !connection || busy;
    element("consent").hidden = !can("consent");
    element("consent").disabled = locked;
    element("stop").hidden = element("withdraw").hidden = !can("stop");
    element("send").disabled = locked || !can("turn");
    element("message").disabled = locked || !can("turn");
    element("turnForm").hidden = Boolean(session) && !can("turn");
    element("stop").disabled = !session || Boolean(safetyClient.pending);
    element("withdraw").disabled = element("stop").disabled;
    element("retryPanel").hidden = !pending();
    element("retry").hidden = !client.pending;
    element("retrySafety").hidden = !safetyClient.pending;
    element("retry").disabled = busy;
    element("retrySafety").disabled = busy;
    document.querySelectorAll("[data-mutation]").forEach(control => { control.disabled = locked; });
}

function errorMessage(error) {
    element("error").textContent = error.message + (pending() ? " The outcome is uncertain. Use exact retry with the same credentials. Stop and withdrawal remain available." : " Reload current state before trying a revised command.");
    element("error").focus();
}

async function run(action) {
    if (busy) return;
    busy = true;
    element("error").textContent = "";
    controls();
    try { await action(); }
    catch (error) { errorMessage(error); }
    finally { busy = false; controls(); }
}

function resetView() {
    session = null;
    for (const id of ["state", "facts", "drafts", "publications", "history", "inspector", "allowedActions", "providerControls", "offlineOps"]) element(id).replaceChildren();
    element("message").value = "";
    controls();
}

const ACTION_LABELS = {
    consent: "Give simulation consent", turn: "Submit customer response", confirm: "Confirm exact fact",
    correct: "Create pending correction", stop: "Stop conversation", withdraw: "Withdraw consent",
    approve: "Approve suggestion", edit: "Edit suggestion", validate: "Validate suggestion", reject: "Reject suggestion",
    recording_consent: "Consent to one synthetic recording", transcript_submit: "Submit reviewed transcript"
};

function renderAllowedActions(current, customer) {
    const target = element("allowedActions");
    target.replaceChildren();
    const events = current.allowed_events || [];
    if (!events.length) {
        target.append(node("p", "No customer or review actions are permitted in this state.", "muted"));
        return;
    }
    for (const event of events) {
        const label = node("span", ACTION_LABELS[event] || event, "badge");
        target.append(label);
    }
}

async function openSession(sid) {
    const activeConnection = connection;
    const requestGeneration = ++generation;
    resetView();
    const result = await client.request("/v1/rm/sessions/" + encodeURIComponent(sid), activeConnection.token);
    if (requestGeneration !== generation || connection !== activeConnection) return;
    session = result;
    stored("rm-session-" + activeConnection.role, result.session_id);
    render();
}

async function reload() {
    if (session) await openSession(session.session_id);
}

async function inbox() {
    const activeConnection = connection;
    const result = await client.request("/v1/rm/sessions", activeConnection.token);
    if (activeConnection !== connection) return;
    element("inbox").replaceChildren();
    element("sessionsTitle").textContent = activeConnection.role === "rm" ? "Assigned RM inbox" : "Your fictional sessions";
    for (const item of result.sessions) {
        element("inbox").append(button(item.scenario + " · " + item.stage + " · " + item.session_id.slice(0, 8), () => openSession(item.session_id)));
    }
    if (!result.sessions.length) element("inbox").append(node("p", "No authorized sessions yet."));
    return result.sessions;
}

async function mutate(suffix, fields, executor = client) {
    const captured = session;
    const activeConnection = connection;
    if (!captured) throw new Error("Select a session first.");
    stored("rm-uncertain", "A command may have been interrupted. Reload the session and inspect its history before sending a new command. Exact request bodies and tokens are not saved across reloads.");
    try {
        const result = await executor.command("/v1/rm/sessions/" + captured.session_id + suffix, activeConnection.token, captured.state_version, fields);
        element("feedback").textContent = "Command recorded · audit " + (result.audit_id ?? "available in event history");
        if (suffix === "/turns") element("message").value = "";
        if (connection === activeConnection) {
            await openSession(captured.session_id);
            await inbox();
        }
    } catch (error) {
        if (error.definite && connection === activeConnection) await openSession(captured.session_id);
        throw error;
    } finally {
        if (!pending()) stored("rm-uncertain", null);
    }
}

function render() {
    const current = session;
    const customer = connection.role === "customer";
    const active = current.status === "ACTIVE" && current.consent;
    const state = element("state");
    state.replaceChildren();
    for (const text of [current.status, current.stage, "Version " + current.state_version, "Consent " + (current.consent ? "granted" : "not active")]) state.append(node("span", text, "badge"));
    state.append(node("p", "Session " + current.session_id + " · assigned to " + current.assigned_rm));
    state.append(node("p", "Allowed next suggestion stages: " + (current.allowed_next_stages.join(", ") || "none")));
    if (current.closure_reason) state.append(node("p", "Reason: " + current.closure_reason));
    if (current.handoff === "SIMULATED_ONLY") state.append(node("p", "Simulated handoff only. No staff were contacted.", "notice"));
    element("disclosure").textContent = current.disclosure;
    const publications = element("publications");
    publications.replaceChildren();
    for (const publication of current.publications) {
        const item = node("article", undefined, "record");
        item.append(node("strong", "Approved in simulation · version " + publication.state_version), node("p", publication.text), node("p", "Reviewed by " + publication.reviewer + " · historical record", "muted"));
        detail(item, "Published evidence", publication.envelope.citations);
        publications.append(item);
    }
    if (!current.publications.length) publications.append(node("p", "No approved messages yet. Suggestions remain private to the assigned RM."));
    const history = node("ol");
    for (const event of current.history) history.append(node("li", event.kind + " · " + event.reason + " · version " + event.state_version + " · " + event.at));
    element("history").replaceChildren(history);
    renderFacts(current, customer, active);
    renderDrafts(current, customer, active);
    renderAllowedActions(current, customer);
    const inspector = element("inspector");
    inspector.replaceChildren();
    detail(inspector, "Policy, content and gate versions", {...current.manifest, evidence: Object.keys(current.manifest.evidence), blocks: Object.keys(current.manifest.blocks)});
    detail(inspector, "Assignment, confirmed needs and suppression", {assigned_rm: current.assigned_rm, assignment_version: current.assignment_version, need_summary: current.need_summary, suppressed_offers: current.suppressed_offers, release: current.release});
    detail(inspector, "Command identifiers and review status", {history: current.history, drafts: current.drafts.map(draft => ({id: draft.id, status: draft.status, expires: draft.expires}))});
    controls();
    refreshOffline().catch(() => {});
}

function renderFacts(current, customer, active) {
    const target = element("facts");
    target.replaceChildren();
    for (const fact of current.facts) {
        const item = node("article", undefined, "record" + (fact.status === "PENDING" ? " pending" : ""));
        item.append(node("h3", fact.key + ": " + fact.value), node("p", fact.status + " · collected " + fact.collected + " · expires " + fact.expires));
        detail(item, "Provenance / correction link", {id: fact.id, source: fact.source, confirmation_source: fact.confirmation_source, superseded_by: fact.superseded_by});
        if (customer && active && ["PENDING", "CONFIRMED"].includes(fact.status)) {
            const label = node("label", "Correct " + fact.key);
            const select = node("select");
            for (const value of values[fact.key] || []) {
                const option = node("option", value);
                option.value = value;
                option.selected = value === fact.value;
                select.append(option);
            }
            label.append(select);
            const correct = button("Create pending correction", () => mutate("/facts/" + fact.id + "/correct", {value: select.value}));
            correct.dataset.mutation = "true";
            item.append(label, correct);
            if (fact.status === "PENDING") {
                const permissionLabel = node("label");
                const permission = node("input");
                permission.type = "checkbox";
                permission.style.width = "auto";
                permissionLabel.append(permission, document.createTextNode(" I explicitly permit discussion of this confirmed need"));
                const confirm = button("Confirm exact value: " + fact.value, () => mutate("/facts/" + fact.id + "/confirm", {value: fact.value, discussion_permission: permission.checked}));
                confirm.dataset.mutation = "true";
                item.append(permissionLabel, confirm);
            }
        }
        target.append(item);
    }
    if (!current.facts.length) target.append(node("p", "No facts collected. Nothing is inferred from collections or external history."));
}

function renderDrafts(current, customer, active) {
    const target = element("drafts");
    target.replaceChildren();
    element("reviewHelp").textContent = customer ? "Customer view shows review status only, never pending suggestion text. Switch to the assigned RM with its own token to review." : "Exact approved-block gate: edits cannot invent wording, fees, claims or citations. Validate/edit is a saved, versioned action. Only Approve publishes.";
    for (const draft of current.drafts) {
        const item = node("article", undefined, "record pending");
        item.append(node("h3", draft.status), node("p", "Draft " + draft.id + " · expires " + draft.expires));
        if (!customer && draft.envelope) {
            item.append(node("strong", "Outcome: " + draft.envelope.outcome), node("p", draft.envelope.text));
            const evidence = draft.envelope.citations.map(citation => ({...citation, document: current.manifest.evidence[citation.id]}));
            detail(item, "Evidence, limitations and rationale", {evidence, rationale_fact_ids: draft.envelope.rationale_fact_ids, uncertainty: draft.envelope.uncertainty, next_stage: draft.envelope.next_stage});
            if (active && draft.status === "PENDING_REVIEW") {
                let editedBlocks = [...draft.envelope.blocks];
                const label = node("label", "Edit suggestion text (approved wording only)");
                const editor = node("textarea");
                editor.rows = 5;
                editor.maxLength = 4000;
                editor.value = draft.envelope.text;
                label.append(editor);
                const reorder = button("Reverse approved block order", async () => {
                    editedBlocks.reverse();
                    editor.value = editedBlocks.map(block => current.manifest.blocks[block] ?? current.manifest.evidence[block].answer).join("\n\n");
                    element("feedback").textContent = "Block order changed locally. Save or validate before approval.";
                });
                reorder.dataset.mutation = "true";
                const actions = node("div", undefined, "actions");
                for (const [action, title] of [["edit", "Save edit"], ["validate", "Validate edited suggestion"], ["approve", "Approve in simulation"], ["reject", "Reject"]]) {
                    const control = button(title, async () => {
                        if (action === "approve" && (editor.value !== draft.envelope.text || JSON.stringify(editedBlocks) !== JSON.stringify(draft.envelope.blocks))) throw new Error("Save or validate the edited text before approval; unsaved changes are not approved.");
                        await mutate("/drafts/" + draft.id + "/" + action, ["edit", "validate"].includes(action) ? {envelope: {...draft.envelope, blocks: editedBlocks, text: editor.value}} : {});
                    });
                    control.dataset.mutation = "true";
                    actions.append(control);
                }
                item.append(label, reorder, actions);
            }
        }
        target.append(item);
    }
    if (!current.drafts.length) target.append(node("p", "No suggestions yet. Customer consent is required first."));
}

function syntheticWav() {
    // A tiny silent 16-bit PCM mono 16 kHz clip so the offline audio path can be
    // exercised in the browser without a microphone. It is not real customer audio.
    const rate = 16000, frames = 1600, dataBytes = frames * 2;
    const buffer = new ArrayBuffer(44 + dataBytes);
    const view = new DataView(buffer);
    const ascii = (offset, text) => { for (let index = 0; index < text.length; index++) view.setUint8(offset + index, text.charCodeAt(index)); };
    ascii(0, "RIFF"); view.setUint32(4, 36 + dataBytes, true); ascii(8, "WAVE");
    ascii(12, "fmt "); view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true);
    view.setUint32(24, rate, true); view.setUint32(28, rate * 2, true); view.setUint16(32, 2, true); view.setUint16(34, 16, true);
    ascii(36, "data"); view.setUint32(40, dataBytes, true);
    return new Uint8Array(buffer);
}

function jobRecord(job) {
    const item = node("article", undefined, "record" + (job.status === "UNCERTAIN" ? " pending" : ""));
    item.append(node("h4", job.kind + " job · " + job.status), node("p", "ID " + job.id + " · deadline " + job.deadline + " · cancelled " + job.cancelled));
    item.append(node("p", "Accounting (fake): held " + job.accounting.held + " · spent " + job.accounting.spent + " " + job.accounting.unit + " · pricing " + job.accounting.pricing_version, "muted"));
    if (job.shadow_proposal) detail(item, "Shadow mediator proposal (suggestion only, never published)", job.shadow_proposal);
    return item;
}

let lastPlayback = null;

function sessionPath() {
    return "/v1/rm/sessions/" + encodeURIComponent(session.session_id);
}

async function refreshOffline() {
    if (!connection) return;
    await renderProviderControls();
    const target = element("offlineOps");
    if (!session) {
        target.replaceChildren(node("p", connection.role === "operator"
            ? "Operator view: provider controls are above. Select a customer or RM session for job and audio controls."
            : "Select a session to see offline job and audio controls."));
        return;
    }
    const activeConnection = connection;
    const activeSession = session;
    const customer = activeConnection.role === "customer";
    const rm = activeConnection.role === "rm";
    const path = sessionPath();
    const jobs = await client.request(path + "/jobs", activeConnection.token).catch(() => ({jobs: []}));
    if (activeConnection !== connection || activeSession !== session) return;
    const budget = await client.request(path + "/budget", activeConnection.token).catch(() => null);
    if (activeConnection !== connection || activeSession !== session) return;
    target.replaceChildren();
    target.append(node("h3", "Spending status (fake units)"));
    target.append(node("p", budget ? "Held " + budget.held + " · reported " + budget.reported + " " + budget.unit + ". live_ready " + budget.live_ready + "."
                                   : "Budget unavailable for this role.", "muted"));
    target.append(node("h3", "Offline jobs for this session"));
    if (jobs.jobs.length) {
        for (const job of jobs.jobs) {
            const item = jobRecord(job);
            if ((customer || rm) && ["QUEUED", "DISPATCHING"].includes(job.status)) {
                item.append(button("Cancel job", () => mutate("/jobs/" + job.id + "/cancel", {})));
            }
            if (customer && job.kind === "tts" && job.status === "SUCCEEDED") {
                item.append(button("Authorize playback of approved message", async () => {
                    const result = await client.command(sessionPath() + "/playbacks/authorize", connection.token, session.state_version, {job_id: job.id});
                    lastPlayback = result.playback_id;
                    element("feedback").textContent = "Playback authorized for the approved publication only.";
                    await reload();
                }));
            }
            target.append(item);
        }
    } else target.append(node("p", "No offline jobs yet.", "muted"));
    if (rm) renderTtsRequest(target, activeSession, path);
    if (customer && activeSession.status === "ACTIVE") {
        renderRecording(target, activeSession);
        await renderTranscripts(target, path, jobs.jobs);
    }
    if (customer && lastPlayback && activeSession.status === "ACTIVE") await renderPlayback(target, path);
}

function renderTtsRequest(target, activeSession, path) {
    target.append(node("h3", "Request synthetic speech (TTS)"));
    if (!activeSession.publications.length) {
        target.append(node("p", "Approve a suggestion first; TTS only speaks an already-approved publication.", "muted"));
        return;
    }
    const label = node("label", "Already-approved published message");
    const select = node("select");
    for (const publication of activeSession.publications) {
        const option = node("option", "v" + publication.state_version + " · " + publication.text.slice(0, 60));
        option.value = publication.id;
        select.append(option);
    }
    label.append(select);
    target.append(label, button("Request TTS job for selected approval", () => mutate("/jobs", {kind: "tts", publication_id: select.value})),
                  node("p", "TTS renders only an already-approved publication and refuses after stop/withdrawal. Output is a synthetic marker, not live speech.", "muted"));
}

function renderRecording(target, activeSession) {
    target.append(node("h3", "Synthetic speech-to-text"));
    if (!activeSession.allowed_events.includes("recording_consent")) {
        target.append(node("p", "Recording is not permitted in the current state.", "muted"));
        return;
    }
    target.append(button("Record synthetic clip (consent + upload)", recordSynthetic),
                  node("p", "Uploads a tiny silent synthetic WAV: real audio is never captured. The result is a transcript to review, never auto-confirmed facts.", "muted"));
}

async function recordSynthetic() {
    const captured = session;
    const activeConnection = connection;
    const recording = await client.command(sessionPath() + "/recordings", activeConnection.token, captured.state_version, {granted: true});
    await openSession(captured.session_id);
    if (connection !== activeConnection || !session) return;
    await client.upload(sessionPath() + "/recordings/" + recording.recording_id + "/upload", activeConnection.token, syntheticWav(),
                        {"X-RM-Command-ID": client.makeId(), "X-RM-Expected-Version": String(session.state_version)});
    element("feedback").textContent = "Synthetic clip uploaded. Run the offline worker (operator) to stage the transcript.";
    await reload();
}

async function renderTranscripts(target, path, jobs) {
    const ids = jobs.map(job => job.transcript_id).filter(Boolean);
    if (!ids.length) return;
    target.append(node("h3", "Transcript review"));
    for (const id of ids) {
        const transcript = await client.request(path + "/transcripts/" + id, connection.token).catch(() => null);
        if (!transcript) continue;
        const item = node("article", undefined, "record pending");
        item.append(node("h4", "Transcript " + transcript.status + " · revision " + transcript.revision),
                    node("p", "Recognition confidence: " + (transcript.confidence === null ? "unknown" : transcript.confidence) + " · review required: " + transcript.review_required, "muted"));
        if (transcript.status === "PENDING_REVIEW") {
            const label = node("label", "Correct the transcript before submitting");
            const editor = node("textarea");
            editor.rows = 3; editor.maxLength = 4000; editor.value = transcript.text || "";
            label.append(editor);
            item.append(label,
                        button("Save correction", () => mutate("/transcripts/" + id + "/revise", {revision: transcript.revision, text: editor.value})),
                        button("Submit reviewed transcript", () => mutate("/transcripts/" + id + "/submit", {revision: transcript.revision, text_hash: transcript.text_hash})),
                        node("p", "Submitting records the reviewed text as a customer input; it does not confirm any fact.", "muted"));
        } else item.append(node("p", "Text: " + (transcript.text || "(submitted or stale; no text retained)"), "muted"));
        target.append(item);
    }
}

async function renderPlayback(target, path) {
    const playback = await client.request(path + "/playbacks/" + lastPlayback, connection.token).catch(() => null);
    if (!playback) return;
    target.append(node("h3", "Playback of approved message"));
    target.append(node("p", "Playback " + playback.status + " · audio_hash " + playback.audio_hash + " · synthetic marker only.", "muted"));
    if (playback.status === "AUTHORIZED") {
        target.append(button("Start synthetic playback", async () => {
            await client.command(sessionPath() + "/playbacks/" + lastPlayback + "/start", connection.token, session.state_version, {});
            await reload();
        }));
    }
    if (["AUTHORIZED", "STARTED"].includes(playback.status)) {
        target.append(node("p", "Stop or withdraw above to cancel playback. No playback continues after the session closes.", "muted"));
    }
}

async function renderProviderControls() {
    const target = element("providerControls");
    target.replaceChildren();
    if (connection.role !== "operator") {
        target.append(node("p", "Provider controls require the operator token. Accounting is fake microcredits and live dispatch is blocked for every role.", "muted"));
        return;
    }
    const state = await client.request("/v1/rm/provider-controls", connection.token).catch(() => null);
    if (!state) { target.append(node("p", "Provider controls unavailable.", "muted")); return; }
    target.append(node("h3", "Provider controls"));
    target.append(node("p", "Paid activation: " + state.paid_activation + ". Live provider dispatch is blocked; a placeholder or missing key fails with PLACEHOLDER_KEY or LIVE_NOT_READY."));
    target.append(node("p", "Kill switch " + (state.controls.killed ? "ON (dispatch blocked)" : "off") + " · blocked_until " + state.controls.blocked_until + " · unit " + state.budget.unit + " · live_ready " + state.budget.live_ready, "muted"));
    const limits = {};
    const configure = node("div");
    for (const field of ["call_limit", "session_limit", "day_limit"]) {
        const label = node("label", field);
        const input = node("input");
        input.type = "number"; input.min = "0"; input.value = String(state.controls[field] ?? 0);
        limits[field] = input;
        label.append(input);
        configure.append(label);
    }
    const pricingLabel = node("label", "pricing_version (must start with fake-)");
    const pricing = node("input");
    pricing.value = state.controls.pricing_version || "fake-fixture-v1";
    pricingLabel.append(pricing);
    configure.append(pricingLabel);
    const actions = node("div", undefined, "actions");
    actions.append(
        button(state.controls.killed ? "Allow offline dispatch (kill switch off)" : "Kill switch on (block dispatch)",
               () => operatorPost("kill", {enabled: !state.controls.killed})),
        button("Configure fake limits (immutable after first reservation)", () => operatorPost("configure", {
            call_limit: Number(limits.call_limit.value), session_limit: Number(limits.session_limit.value),
            day_limit: Number(limits.day_limit.value), pricing_version: pricing.value})),
        button("Run offline worker once", () => operatorPost("run", {})));
    const reconcileJob = node("input");
    reconcileJob.placeholder = "uncertain job id";
    const reconcileActual = node("input");
    reconcileActual.type = "number"; reconcileActual.min = "0"; reconcileActual.placeholder = "actual fake units";
    const reconcileReceipt = node("input");
    reconcileReceipt.placeholder = "accounting reference";
    const reconcileLabel = node("label", "Reconcile an uncertain charge (independently established, never resurrects output)");
    reconcileLabel.append(reconcileJob, reconcileActual, reconcileReceipt);
    const reconcile = button("Reconcile uncertain job", () => operatorPost("reconcile", {
        job_id: reconcileJob.value, actual: Number(reconcileActual.value), receipt: reconcileReceipt.value}));
    target.append(configure, actions, reconcileLabel, reconcile,
                  node("p", "The worker runs only offline fake jobs. It never makes a paid provider call and does not auto-retry. Reconciliation is idempotent for the same amount/reference.", "muted"));
}

async function operatorPost(action, fields) {
    await client.command("/v1/rm/provider-controls/" + action, connection.token, 0, fields);
    element("feedback").textContent = "Operator control recorded (offline only).";
    await refreshOffline();
}

element("connectForm").onsubmit = event => {
    event.preventDefault();
    run(async () => {
        if (pending()) throw new Error("Resolve the uncertain command before switching credentials or roles.");
        const role = element("role").value;
        const field = {customer: "customerToken", rm: "rmToken", operator: "operatorToken"}[role];
        const token = element(field).value.trim();
        if (!token) throw new Error("Enter the token for the selected role.");
        generation++;
        connection = null;
        element("connectionStatus").textContent = "Checking selected credentials…";
        resetView();
        element("inbox").replaceChildren();
        const health = await client.request("/health", "");
        if (!health.rm_enabled) throw new Error("RM_DISABLED: restart with RM_ENABLE_LAB=1 and a configured RM_RM_TOKEN.");
        if (role === "operator") {
            connection = {role, token};
            await client.request("/v1/rm/provider-controls", token);
            element("connectionStatus").textContent = "Connected as operator. Provider accounting is fake and live dispatch is blocked.";
            await refreshOffline();
            return;
        }
        const scenarios = await client.request("/v1/rm/scenarios", token);
        connection = {role, token};
        try {
            const sessions = await inbox();
            element("scenario").replaceChildren();
            for (const scenario of scenarios.scenarios) {
                const option = node("option", scenario.name);
                option.value = scenario.id;
                element("scenario").append(option);
            }
            element("scenarioDescription").textContent = scenarios.scenarios[0]?.description || "";
            element("connectionStatus").textContent = "Connected as " + role + ". No provider calls from this workbench." + (health.voice_enabled ? " Warning: legacy voice is enabled; restart with RM_ENABLE_AUDIO=0." : "");
            const restored = stored("rm-session-" + role);
            if (restored && sessions.some(item => item.session_id === restored)) await openSession(restored);
            else if (restored) stored("rm-session-" + role, null);
        } catch (error) {
            connection = null;
            resetView();
            throw error;
        }
    });
};

element("createForm").onsubmit = event => {
    event.preventDefault();
    run(async () => {
        stored("rm-uncertain", "Session creation may have been interrupted. Reconnect and check the session list before creating another session.");
        try {
            const result = await client.command("/v1/rm/sessions", connection.token, 0, {synthetic: true, scenario: element("scenario").value});
            await openSession(result.session_id);
            await inbox();
        } finally { if (!pending()) stored("rm-uncertain", null); }
    });
};

element("turnForm").onsubmit = event => { event.preventDefault(); run(() => mutate("/turns", {text: element("message").value})); };
element("consent").onclick = () => run(() => mutate("/consent", {granted: true, notice_version: session.notice_version}));
element("refresh").onclick = () => run(reload);
element("refreshInbox").onclick = () => run(inbox);
element("refreshOps").onclick = () => run(refreshOffline);

for (const action of ["stop", "withdraw"]) element(action).onclick = async () => {
    if (safetyClient.pending || !session || connection?.role !== "customer") return;
    element("stop").disabled = element("withdraw").disabled = true;
    try {
        await mutate(action === "stop" ? "/turns" : "/consent", action === "stop" ? {text: "stop"} : {granted: false, notice_version: session.notice_version}, safetyClient);
    } catch (error) { errorMessage(error); }
    finally { controls(); }
};

for (const [id, executor] of [["retry", client], ["retrySafety", safetyClient]]) element(id).onclick = () => run(async () => {
    try {
        const result = await executor.retry(connection.token);
        if (result.session_id) await openSession(result.session_id);
        else await reload();
        await inbox();
        element("feedback").textContent = "Original command receipt recovered. Current server state reloaded; historical receipt is not a new publication.";
    } catch (error) {
        if (error.definite) await reload();
        throw error;
    } finally { if (!pending()) stored("rm-uncertain", null); }
});

element("disconnect").onclick = () => {
    if (busy || pending()) {
        errorMessage(new Error("Resolve the in-flight/uncertain command before disconnecting. Reloading loses its exact retry body; inspect server history afterwards."));
        return;
    }
    connection = null;
    generation++;
    stored("rm-session-customer", null);
    stored("rm-session-rm", null);
    stored("rm-uncertain", null);
    element("customerToken").value = element("rmToken").value = element("operatorToken").value = "";
    element("inbox").replaceChildren();
    lastPlayback = null;
    element("connectionStatus").textContent = "Disconnected. Credentials and remembered session cleared.";
    resetView();
};

if (stored("rm-uncertain")) element("error").textContent = stored("rm-uncertain");

// Opt-in local preview convenience. Any failure, a 404, or an off gate leaves today's
// behaviour exactly as it was: empty fields and no notice.
async function loadPreviewIdentities() {
    let data;
    try {
        const response = await fetch("/v1/preview/identities", {headers: {Accept: "application/json"}});
        if (!response.ok) return;
        data = await response.json();
    } catch {
        return;
    }
    if (!data || data.preview !== true) return;
    const identities = data.identities || {};
    for (const [role, field] of [["customer", "customerToken"], ["rm", "rmToken"], ["operator", "operatorToken"]]) {
        const token = identities[role];
        if (typeof token === "string" && token) element(field).value = token;
    }
    element("previewNotice").hidden = false;
}

loadPreviewIdentities();
controls();
