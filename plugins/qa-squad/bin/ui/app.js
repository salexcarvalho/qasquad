/*
 * qa-squad local editor (spec 006). No framework and no build step: this file only talks to the
 * daemon that served it, through the signed client in core.js.
 *
 * Every value that comes from a recorded session is put into the page with `textContent` or a text
 * node, never as HTML, and never into a URL or event attribute, so a hostile page title, selector
 * or console line is shown as plain text. `h` refuses attributes that could run or load anything.
 */
(function (root) {
  "use strict";

  const BLOCKED_ATTRIBUTE = /^(on|href|src|srcdoc|style|formaction|action|xlink)/i;
  const API = "/v1/ui/sessions";
  const TEXT = "text";
  const CLICK = "click";
  const CLASS_ACTIVE = "active";
  const CLASS_ERROR = "error";
  const NO_TEMPLATE = "";
  const ASSERT_TEXT = "text";
  const SMALL = "small";
  const DANGER = "danger";
  const PLAIN = "plain";
  const HIDDEN = "hidden";
  const STEP = "Step ";

  function start(env) {
    const doc = env.document;
    const core = env.core;
    const state = { sessions: [], detail: null, selected: 0, framework: "playwright", draft: null, rows: [], videoUrl: null };
    let client = null;
    let video = null;

    // ---------------------------------------------------------------------------- small DOM helpers
    function h(tag, props, ...children) {
      const el = doc.createElement(tag);
      const spec = props || {};
      if (spec.class) el.className = spec.class;
      if (spec[TEXT] !== undefined) el.textContent = String(spec[TEXT]);
      for (const [name, value] of Object.entries(spec.attrs || {})) {
        if (BLOCKED_ATTRIBUTE.test(name)) throw new Error("attribute not allowed: " + name);
        el.setAttribute(name, String(value));
      }
      for (const [name, value] of Object.entries(spec.props || {})) el[name] = value;
      for (const [name, handler] of Object.entries(spec.on || {})) el.addEventListener(name, handler);
      for (const child of children.flat()) {
        if (child !== null && child !== undefined && child !== false) {
          el.appendChild(typeof child === "string" ? doc.createTextNode(child) : child);
        }
      }
      return el;
    }

    function fill(target, nodes) {
      target.replaceChildren(...nodes.filter((node) => node !== null && node !== undefined && node !== false));
    }

    function byId(id) {
      return doc.getElementById(id);
    }

    function button(label, onClick, extra) {
      return h("button", { text: label, attrs: { type: "button" }, class: extra || "", on: { [CLICK]: onClick } });
    }

    function field(label, input) {
      return h("label", { class: "field" }, h("span", { text: label }), input);
    }

    function option(value, label, selected) {
      return h("option", { text: label, props: { value: String(value), selected: Boolean(selected) } });
    }

    function setStatus(message, failed) {
      const el = byId("status");
      el.textContent = message;
      el.className = failed ? CLASS_ERROR : "";
    }

    // ---------------------------------------------------------------------------- API
    function errorText(reply) {
      try {
        return String(reply.json().error || "request failed");
      } catch (_ignored) {
        return "request failed (" + reply.status + ")";
      }
    }

    async function api(method, path, body) {
      const reply = await client.call(method, path, body);
      if (!reply.ok) throw new Error(errorText(reply));
      return reply;
    }

    async function guarded(action) {
      try {
        await action();
      } catch (err) {
        setStatus(err instanceof core.UntrustedReply ? "The server did not prove it is the qa-squad daemon." : err.message, true);
      }
    }

    function current() {
      return state.detail.steps[state.selected];
    }

    function sessionPath(suffix) {
      return API + "/" + encodeURIComponent(state.detail.id) + (suffix || "");
    }

    // ---------------------------------------------------------------------------- loading
    async function loadSessions() {
      state.sessions = (await api("GET", API)).json().sessions;
      const select = byId("session-select");
      select.replaceChildren(option("", state.sessions.length ? "Choose a session" : "No sessions imported"));
      for (const row of state.sessions) {
        select.appendChild(option(row.id, row.title + " (" + row.id + ", " + row.steps + " steps)"));
      }
    }

    async function openSession(id) {
      state.detail = (await api("GET", API + "/" + encodeURIComponent(id))).json();
      state.selected = 0;
      state.draft = null;
      await loadVideo();
      renderAll();
      await loadTest();
    }

    async function loadVideo() {
      video.removeAttribute(HIDDEN);
      if (state.videoUrl) env.URL.revokeObjectURL(state.videoUrl);
      state.videoUrl = null;
      if (!state.detail.video) {
        video.setAttribute(HIDDEN, HIDDEN);
        return;
      }
      const reply = await api("GET", sessionPath("/video"));
      state.videoUrl = env.URL.createObjectURL(new env.Blob([reply.bytes], { type: "video/webm" }));
      video.src = state.videoUrl;
    }

    async function loadTest() {
      const reply = await api("GET", sessionPath("/test?framework=" + encodeURIComponent(state.framework)));
      byId("test-code").textContent = reply.json().code;
    }

    async function refreshTest() {
      try {
        await loadTest();
      } catch (err) {
        byId("test-code").textContent = "The test cannot be generated: " + err.message;
      }
    }

    // ---------------------------------------------------------------------------- edits
    async function edit(request, followIndex) {
      await guarded(async () => {
        state.detail = (await api("POST", sessionPath("/edit"), request)).json();
        if (followIndex !== undefined) state.selected = Math.max(0, Math.min(followIndex, state.detail.steps.length - 1));
        renderAll();
        setStatus("Saved. SHA256SUMS refreshed and the session validated.", false);
        await refreshTest();
      });
    }

    function select(index) {
      state.selected = index;
      renderSteps();
      renderEditor();
      const offset = state.detail.steps[index].video_offset_ms;
      if (state.detail.video && Number.isFinite(offset)) video.currentTime = offset / 1000;
    }

    // ---------------------------------------------------------------------------- steps and timeline
    function badge(text, title) {
      return h("span", { class: "badge", text, attrs: { title } });
    }

    function stepRow(step) {
      const offset = Number.isFinite(step.video_offset_ms) ? (step.video_offset_ms / 1000).toFixed(1) + " s" : "no video";
      const row = h("li", { class: "step" + (step.index === state.selected ? " selected" : "") },
        button(String(step.index) + ". " + step.label, () => select(step.index), "step-main"),
        badge(offset, "video offset"),
        step.console ? badge(step.console + " console", "console lines during this step") : null,
        step.requests ? badge(step.requests + " requests", "network requests during this step") : null,
        (step.assertions || []).length ? badge((step.assertions || []).length + " assertions", "assertions") : null,
        button("Up", () => edit({ op: "move", index: step.index, to: step.index - 1 }, step.index - 1), SMALL),
        button("Down", () => edit({ op: "move", index: step.index, to: step.index + 1 }, step.index + 1), SMALL));
      row.firstChild.setAttribute("aria-current", step.index === state.selected ? "true" : "false");
      return row;
    }

    function renderSteps() {
      state.rows = state.detail.steps.map(stepRow);
      byId("steps").replaceChildren(...state.rows);
      byId("steps-title").textContent = state.detail.title + " (" + state.detail.steps.length + " steps)";
    }

    function activeStepAt(seconds) {
      let best = -1;
      let bestOffset = -1;
      for (const step of state.detail.steps) {
        const offset = step.video_offset_ms;
        if (Number.isFinite(offset) && offset <= seconds * 1000 && offset >= bestOffset) {
          best = step.index;
          bestOffset = offset;
        }
      }
      return best;
    }

    function markActive() {
      const active = activeStepAt(video.currentTime);
      state.rows.forEach((row, index) => {
        row.className = "step" + (index === state.selected ? " selected" : "") + (index === active ? " " + CLASS_ACTIVE : "");
      });
    }

    // ---------------------------------------------------------------------------- step editor
    function selectorBlock(step) {
      const list = Array.isArray(step.selectors) ? step.selectors : [];
      if (!list.length) return h("p", { text: "No recorded selector alternatives for this step." });
      const items = list.map((alternative, position) => h("li", {},
        h("code", { text: alternative.join(" >> ") }),
        position === 0 ? badge(step.selector_pinned ? "pinned" : "first", "the test uses this one") : null,
        position === 0 ? null : button("Use this selector", () => edit({ op: "select_selector", index: step.index, alternative: position }, step.index), SMALL)));
      return h("div", {}, h("h3", { text: "Selector" }), h("ol", { class: PLAIN }, items));
    }

    function valueBlock(step) {
      if (step.type !== "change") return null;
      if (step.masked === true || step.value === "<masked>") {
        return h("div", {}, h("h3", { text: "Value" }), h("p", { text: "Masked: the test reads it from an environment variable." }));
      }
      const input = h("input", { props: { type: TEXT, value: step.value || "" } });
      const templates = [option(NO_TEMPLATE, "No template (use the typed value)", !step.value_template)];
      for (const template of state.detail.faker) templates.push(option(template, template, template === step.value_template));
      const faker = h("select", {}, templates);
      return h("div", {}, h("h3", { text: "Value" }),
        field("Typed value", input),
        button("Save value", () => edit({ op: "set_value", index: step.index, value: input.value }, step.index)),
        field("Faker placeholder", faker),
        button("Apply placeholder", () => edit({ op: "set_value", index: step.index, value_template: faker.value === NO_TEMPLATE ? null : faker.value }, step.index)));
    }

    function assertionBlock(step) {
      const items = (step.assertions || []).map((item, position) => h("li", {},
        h("code", { text: item.type + ": " + item.expected }),
        badge(item.source + (item.confirmed ? "" : ", unconfirmed"), "source"),
        button("Remove", () => edit({ op: "remove_assertion", index: step.index, position }, step.index), SMALL)));
      const kind = h("select", {}, state.detail.assertion_types.map((name) => option(name, name, name === ASSERT_TEXT)));
      const expected = h("input", { props: { type: TEXT } });
      const selector = h("input", { props: { type: TEXT } });
      const add = () => {
        const body = { op: "add_assertion", index: step.index, type: kind.value, expected: expected.value };
        if (kind.value === "network_status") body.expected = Number(expected.value);
        if (selector.value) body.selector = selector.value;
        return edit(body, step.index);
      };
      return h("div", {}, h("h3", { text: "Assertions" }), h("ul", { class: PLAIN }, items),
        field("Type", kind), field("Expected", expected), field("Selector (optional)", selector),
        button("Insert assertion", add));
    }

    function renderEditor() {
      const step = current();
      fill(byId("editor"), [
        h("h2", { text: STEP + step.index + ": " + step.label }),
        selectorBlock(step), valueBlock(step), assertionBlock(step),
        button("Delete step", () => { if (env.confirm("Delete this step?")) edit({ op: "delete", index: step.index }, step.index); }, DANGER)]);
    }

    // ---------------------------------------------------------------------------- manual case
    function freshDraft() {
      const stored = state.detail.manual_case;
      if (stored) {
        return {
          title: stored.title, description: stored.description || "", expected_result: stored.expected_result,
          steps: stored.steps.map((item) => ({ action: item.action, expected: item.expected || "", step_ref: item.step_ref === undefined ? "" : String(item.step_ref) })),
        };
      }
      return { title: state.detail.title, description: "", expected_result: "", steps: [{ action: "", expected: "", step_ref: "" }] };
    }

    function draftFromRecording() {
      const steps = state.detail.steps.filter((s) => s.type !== "setViewport");
      state.draft.steps = steps.map((s) => ({ action: s.label, expected: "", step_ref: String(s.index) }));
      renderManual();
    }

    function bind(key, input, target) {
      input.addEventListener("input", () => { target[key] = input.value; });
      return input;
    }

    function manualStepRow(item, position) {
      const refs = [option("", "No recorded step", item.step_ref === "")];
      for (const step of state.detail.steps) refs.push(option(step.index, STEP + step.index, String(step.index) === item.step_ref));
      const ref = h("select", {}, refs);
      ref.addEventListener("change", () => { item.step_ref = ref.value; });
      return h("li", { class: "manual-step" },
        field("Action", bind("action", h("input", { props: { type: TEXT, value: item.action } }), item)),
        field("Expected", bind("expected", h("input", { props: { type: TEXT, value: item.expected } }), item)),
        field("Linked step", ref),
        button("Remove", () => { state.draft.steps.splice(position, 1); renderManual(); }, SMALL));
    }

    function manualPayload() {
      const draft = state.draft;
      const payload = {
        title: draft.title, expected_result: draft.expected_result,
        steps: draft.steps.map((item) => {
          const out = { action: item.action };
          if (item.expected) out.expected = item.expected;
          if (item.step_ref !== "") out.step_ref = Number(item.step_ref);
          return out;
        }),
      };
      if (draft.description) payload.description = draft.description;
      return payload;
    }

    async function saveManual() {
      await guarded(async () => {
        state.detail = (await api("PUT", sessionPath("/manual"), manualPayload())).json();
        state.draft = null;
        renderManual();
        setStatus("Manual case saved in manual_case.json.", false);
      });
    }

    async function deleteManual() {
      await guarded(async () => {
        state.detail = (await api("DELETE", sessionPath("/manual"))).json();
        state.draft = null;
        renderManual();
        setStatus("Manual case removed.", false);
      });
    }

    function renderManual() {
      if (!state.draft) state.draft = freshDraft();
      const draft = state.draft;
      fill(byId("manual"), [
        h("h2", { text: "Manual case" }),
        field("Title", bind("title", h("input", { props: { type: TEXT, value: draft.title } }), draft)),
        field("Description", bind("description", h("input", { props: { type: TEXT, value: draft.description } }), draft)),
        h("ol", { class: PLAIN }, draft.steps.map(manualStepRow)),
        button("Add step", () => { draft.steps.push({ action: "", expected: "", step_ref: "" }); renderManual(); }, SMALL),
        button("Draft from recording", draftFromRecording, SMALL),
        field("Expected result", bind("expected_result", h("input", { props: { type: TEXT, value: draft.expected_result } }), draft)),
        button("Save manual case", saveManual),
        state.detail.manual_case ? button("Delete manual case", deleteManual, DANGER) : null]);
    }

    // ---------------------------------------------------------------------------- page
    function renderAll() {
      byId("workspace").removeAttribute(HIDDEN);
      renderSteps();
      renderEditor();
      renderManual();
    }

    function wire() {
      video = byId("video");
      video.addEventListener("timeupdate", markActive);
      byId("session-select").addEventListener("change", (event) => {
        if (event.target.value) guarded(() => openSession(event.target.value));
      });
      const frameworks = byId("framework");
      frameworks.addEventListener("change", () => { state.framework = frameworks.value; guarded(refreshTest); });
    }

    async function init() {
      const parsed = core.parseFragment(env.location.hash);
      if (!parsed) {
        setStatus("Open this page with 'qa-cli ui': the address must carry the session key.", true);
        return;
      }
      env.history.replaceState(null, "", env.location.pathname);
      client = core.createClient({ key: parsed.key, expires: parsed.expires, subtle: env.subtle, fetch: env.fetch, randomBytes: env.randomBytes });
      wire();
      await guarded(async () => {
        await loadSessions();
        setStatus("Choose a session to edit.", false);
      });
    }

    return { init, h, state };
  }

  const api = { start, BLOCKED_ATTRIBUTE };
  if (typeof module === "object" && module.exports) module.exports = api;
  else {
    root.QAUIApp = api;
    root.addEventListener("DOMContentLoaded", () => {
      start({
        document: root.document, location: root.location, history: root.history, core: root.QAUICore, URL: root.URL, Blob: root.Blob,
        subtle: root.crypto.subtle, randomBytes: (bytes) => root.crypto.getRandomValues(bytes),
        fetch: (target, init) => root.fetch(target, init), confirm: (text) => root.confirm(text),
      }).init();
    });
  }
})(typeof globalThis === "object" ? globalThis : this);
