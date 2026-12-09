const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");
const code = readFileSync(path.join(__dirname, "../frontend/settings.js"), "utf8");

function harness(fetch) {
    const make = dataset => ({
        dataset, actions: {}, attributes: {}, classList: { toggle() {} },
        addEventListener(name, handler) { this.actions[name] = handler; },
        setAttribute(name, value) { this.attributes[name] = value; },
    });
    const nodes = new Map();
    const input = make({ setting: "radarUntakenZones" });
    const radius = make({ radius: "500" });
    const auto = make({ mode: "auto" });
    const element = id => {
        if (!nodes.has(id)) nodes.set(id, make({}));
        return nodes.get(id);
    };
    element("shared-settings").querySelectorAll = selector => selector === "[data-setting]"
        ? [input] : [radius, auto];
    const redirects = [];
    vm.runInNewContext(code, {
        document: { getElementById: element },
        window: { addEventListener() {} },
        location: { replace: url => redirects.push(url) },
        fetch,
    });
    return { element, input, radius, auto, redirects };
}

const response = (data, status = 200) => ({ status, ok: status === 200, json: async () => data });
const tick = () => new Promise(resolve => setImmediate(resolve));
const initial = { radiusM: 500, radarMode: "radius", radarUntakenZones: false };

test("settings use only the settings endpoint to load and save search controls", async () => {
    const calls = [];
    const h = harness(async (url, options) => {
        calls.push([url, options]);
        return response({ ...initial, ...(options.body ? JSON.parse(options.body) : {}) });
    });
    await tick();
    assert.equal(h.radius.attributes["aria-pressed"], "true");
    h.input.checked = true;
    await h.input.actions.change();
    assert.equal(h.input.checked, true);
    await h.auto.actions.click();
    assert.equal(h.auto.attributes["aria-pressed"], "true");
    assert.deepEqual(calls.map(([url]) => url), Array(3).fill("/turfradar/api/settings"));
    assert.equal(calls[1][1].method, "PATCH");
    assert.deepEqual(JSON.parse(calls[1][1].body), { radarUntakenZones: true });
    assert.deepEqual(JSON.parse(calls[2][1].body), { radarMode: "auto" });
});

test("a failed save restores the last confirmed settings", async () => {
    const h = harness(async (_, options) => options.method
        ? response(null, 500) : response(initial));
    await tick();
    h.input.checked = true;
    await h.input.actions.change();
    assert.equal(h.input.checked, false);
    assert.match(h.element("settings-status").textContent, /500/);
});

test("an expired session goes to List login", async () => {
    const h = harness(async () => response(null, 401));
    await tick();
    assert.deepEqual(h.redirects, ["/turfradar/?view=list"]);
    assert.equal(h.element("shared-settings").hidden, true);
});
