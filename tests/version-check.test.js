const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = fs.readFileSync(
    path.join(__dirname, "../frontend/version-check.js"),
    "utf8",
);
const currentVersion = "0123456789abcdef";

function createElement(tagName) {
    return {
        tagName,
        children: [],
        listeners: {},
        hidden: false,
        append(...nodes) {
            this.children.push(...nodes);
        },
        appendChild(node) {
            this.children.push(node);
            return node;
        },
        setAttribute(name, value) {
            this[name] = value;
        },
        addEventListener(name, callback) {
            this.listeners[name] = callback;
        },
    };
}

async function loadVersionChecker(serverVersion, fetchError = null) {
    const body = createElement("body");
    const location = {
        href: "https://farstad.se/turfradar/map.html?view=explore&zoom=13",
        reloadCount: 0,
        reload() {
            this.reloadCount += 1;
        },
    };
    let requestOptions;

    const context = {
        URL,
        document: {
            currentScript: {
                src: `https://farstad.se/turfradar/assets/${currentVersion}/version-check.js`,
            },
            head: createElement("head"),
            body,
            visibilityState: "visible",
            createElement,
            addEventListener() {},
        },
        window: {
            location,
            addEventListener() {},
            setInterval() {},
        },
        console: {
            error(message) {
                throw new Error(message);
            },
            warn() {},
        },
        fetch: async (_url, options) => {
            requestOptions = options;
            if (fetchError) throw fetchError;
            return {
                ok: true,
                status: 200,
                json: async () => ({ version: serverVersion }),
            };
        },
    };

    vm.runInNewContext(source, context);
    await new Promise(resolve => setImmediate(resolve));
    const banner = body.children[0];
    return {
        banner,
        updateButton: banner.children[1],
        requestOptions,
        location,
    };
}

test("same version does not show an update message and bypasses cache", async () => {
    const app = await loadVersionChecker(currentVersion);

    assert.equal(app.banner.hidden, true);
    assert.equal(app.requestOptions.cache, "no-store");
});

test("new version shows the message and reloads the same page on request", async () => {
    const app = await loadVersionChecker("fedcba9876543210");

    assert.equal(app.banner.hidden, false);
    assert.equal(app.banner.children[0].children[0].textContent, "Ny version av TurfRadar finns");
    assert.equal(app.banner.children[0].children[1].textContent, "Uppdatera för att få de senaste förbättringarna.");
    assert.equal(app.updateButton.textContent, "Uppdatera");

    await app.updateButton.listeners.click();

    assert.equal(app.location.reloadCount, 1);
    assert.equal(
        app.location.href,
        "https://farstad.se/turfradar/map.html?view=explore&zoom=13",
    );
});

test("offline version check does not show a false update notice or reload", async () => {
    const app = await loadVersionChecker(null, new Error("offline"));

    assert.equal(app.banner.hidden, true);
    assert.equal(app.location.reloadCount, 0);
});
