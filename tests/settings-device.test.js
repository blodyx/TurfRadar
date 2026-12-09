const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");
const code = readFileSync(path.join(__dirname, "../frontend/settings.js"), "utf8");

function harness({ permission = "granted", endpoint = "https://example.test/device",
    registered = true, pushEnabled = true, radarEnabled = true } = {}) {
    const calls = [];
    const nodes = new Map();
    const element = id => {
        if (!nodes.has(id)) nodes.set(id, {
            addEventListener() {}, querySelectorAll: () => [],
        });
        return nodes.get(id);
    };
    vm.runInNewContext(code, {
        document: { getElementById: element },
        window: { Notification: {}, PushManager: {}, addEventListener() {} },
        Notification: { permission, requestPermission() { throw new Error("Unexpected prompt"); } },
        navigator: { serviceWorker: {
            getRegistration: async () => ({ pushManager: {
                getSubscription: async () => endpoint ? { endpoint } : null,
            } }),
        } },
        fetch: async (url, options) => {
            calls.push([url, options]);
            return { status: 200, ok: true, json: async () => url.endsWith("/settings")
                ? { pushEnabled, radarEnabled } : { registered } };
        },
    });
    return { calls, element };
}
const tick = () => new Promise(resolve => setImmediate(resolve));

test("existing subscription is verified for the account without prompting", async () => {
    const h = harness();
    await tick();
    assert.match(h.element("settings-device-push").textContent, /aktiverade på den här enheten/);
    assert.equal(h.element("settings-enable-push").hidden, true);
    assert.equal(h.calls[1][0], "/turfradar/api/push/device-status");
    assert.equal(h.calls[1][1].method, "POST");
    assert.deepEqual(JSON.parse(h.calls[1][1].body), { endpoint: "https://example.test/device" });
});

test("a local subscription alone does not count as enabled for this account", async () => {
    const h = harness({ registered: false });
    await tick();
    assert.match(h.element("settings-device-push").textContent, /inte aktiverade/);
    assert.equal(h.element("settings-enable-push").hidden, false);
});

test("registered devices distinguish account push off, radar off and blocked browser permission", async () => {
    const off = harness({ pushEnabled: false });
    const radarOff = harness({ radarEnabled: false });
    const denied = harness({ permission: "denied" });
    await tick();
    assert.match(off.element("settings-device-push").textContent, /avstängda för kontot/);
    assert.match(radarOff.element("settings-device-push").textContent, /radarbevakningen är avstängd/);
    assert.match(denied.element("settings-device-push").textContent, /blockerade/);
    assert.equal(denied.calls.length, 1);
});
