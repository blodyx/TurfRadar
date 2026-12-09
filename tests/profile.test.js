const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");
const source = fs.readFileSync(path.join(__dirname, "../frontend/profile.js"), "utf8");
const tick = () => new Promise(resolve => setImmediate(resolve));

class Element {
    constructor(tag = "div") {
        this.tag = tag;
        this.children = [];
        this.listeners = {};
        this.attributes = {};
        this.textContent = "";
    }
    appendChild(child) { this.children.push(child); return child; }
    replaceChildren() { this.children = []; }
    setAttribute(key, value) { this.attributes[key] = value; }
    addEventListener(event, callback) { this.listeners[event] = callback; }
    emit(event) { return this.listeners[event]?.({ preventDefault() {} }); }
}

function harness(fetch) {
    const elements = new Map();
    const storage = new Map();
    const redirects = [];
    vm.runInNewContext(source, {
        document: {
            getElementById(id) {
                if (!elements.has(id)) elements.set(id, new Element());
                return elements.get(id);
            },
            createElement: tag => new Element(tag),
        },
        window: { location: { replace: url => redirects.push(url) } },
        sessionStorage: { setItem: (key, value) => storage.set(key, value) },
        fetch, AbortSignal, Date, Map,
        setInterval() { throw new Error("Profile must not poll"); },
    });
    return { elements, storage, redirects };
}

const counts = { zones: 100, areas: 2, regions: 1, countries: 1, players: 3, assists: 4 };
const profile = { user: { name: "<not HTML>", turfUserId: 42 }, counts };
const emptyNearest = {
    user: {},
    nearest: Object.fromEntries(
        ["uniquePlayer", "assist", "untakenZone", "ftt", "newArea", "newRegion", "newCountry"]
            .map(key => [key, null])
    ),
};
const ok = data => ({ ok: true, status: 200, json: async () => data });

test("history renders independently while nearest is slow; repeated refresh is coalesced", async () => {
    let finishNearest;
    const calls = [];
    const h = harness(async url => {
        calls.push(url);
        if (url.endsWith("/nearest")) return new Promise(resolve => { finishNearest = resolve; });
        return ok(profile);
    });
    await tick();
    assert.equal(h.elements.get("profile-history").children.length, 6);
    assert.match(h.elements.get("profile-identity").textContent, /<not HTML>/);
    assert.equal(h.elements.get("profile-nearest").children.length, 0);
    h.elements.get("refresh-nearest").emit("click");
    assert.equal(calls.filter(url => url.endsWith("/nearest")).length, 1);
    finishNearest(ok(emptyNearest));
    await tick();
    assert.equal(h.elements.get("profile-nearest").children.length, 7);
});

test("history loads only when opened and supports paging without duplicate requests", async () => {
    const calls = [];
    const h = harness(async url => {
        calls.push(url);
        if (url.endsWith("/nearest")) return ok(emptyNearest);
        if (url.includes("/history/")) {
            const offset = Number(new URL(url, "https://example.test").searchParams.get("offset"));
            return ok({
                items: Array.from({ length: offset ? 2 : 50 }, (_, n) => ({
                    id: offset + n, name: `Zone ${offset + n}`, source: "imported",
                })),
                nextOffset: offset ? null : 50,
            });
        }
        return ok(profile);
    });
    await tick();
    assert.equal(calls.length, 2);
    const details = h.elements.get("profile-history").children[0];
    details.open = true;
    details.emit("toggle");
    details.emit("toggle");
    await tick();
    const list = details.children.find(child => child.tag === "ul");
    const button = details.children.find(child => child.tag === "button");
    assert.equal(list.children.length, 50);
    assert.equal(calls.length, 3);
    button.emit("click");
    await tick();
    assert.equal(list.children.length, 52);
    assert.equal(button.hidden, true);
});

test("UT map action targets the owned zone, not its owner's live location", async () => {
    const data = structuredClone(emptyNearest);
    data.nearest.uniquePlayer = {
        name: "Owner", zoneName: "Zone", zoneId: 123,
        zoneLatitude: 63, zoneLongitude: 20, latitude: 64, longitude: 21, distanceM: 1234,
    };
    const h = harness(async url => ok(url.endsWith("/nearest") ? data : profile));
    await tick();
    const card = h.elements.get("profile-nearest").children[0];
    card.children.find(child => child.tag === "a").emit("click");
    const target = JSON.parse(h.storage.get("turfradar-map-target"));
    assert.equal(target.latitude, 63);
    assert.equal(target.longitude, 20);
    assert.equal(target.zoneId, 123);
    assert.equal(target.objectType, "zone");
    assert.equal(h.storage.get("turfradar-map-mode"), "explore");
});

test("missing position leaves history visible, and retry recovers nearest", async () => {
    let hasPosition = false;
    const h = harness(async url => url.endsWith("/nearest")
        ? hasPosition ? ok(emptyNearest) : { ok: false, status: 409 }
        : ok(profile));
    await tick();
    assert.equal(h.elements.get("profile-history").children.length, 6);
    assert.match(h.elements.get("nearest-status").textContent, /Ingen känd Turf-position/);
    hasPosition = true;
    h.elements.get("refresh-nearest").emit("click");
    await tick();
    assert.equal(h.elements.get("profile-nearest").children.length, 7);
});

test("Nearest zone cards restore taken geography colors and accessible labels", async () => {
    const data = structuredClone(emptyNearest);
    data.nearest.untakenZone = {
        name: "Testzon", zoneId: 7, distanceM: 500,
        areaName: "Umeå", areaTaken: true,
        regionName: "Västerbotten", regionTaken: false,
        effectiveCountry: "SE", countryTaken: true,
    };
    data.nearest.assist = { name: "Turfare", distanceM: 500 };
    const h = harness(async url => ok(url.endsWith("/nearest") ? data : profile));
    await tick();
    const cards = h.elements.get("profile-nearest").children;
    const tags = cards[2].children[0].children.find(node => node.className === "zone-scopes").children;
    assert.deepEqual(tags.map(tag => [tag.textContent, tag.className, tag.attributes["aria-label"]]), [
        ["Umeå", "scope-tag taken", "Kommun: Umeå – tagen"],
        ["Västerbotten", "scope-tag untaken", "Region: Västerbotten – inte registrerad som tagen"],
        ["Sverige", "scope-tag taken", "Land: Sverige – tagen"],
    ]);
    assert.equal(cards[1].children[0].children.some(node => node.className === "zone-scopes"), false);
});

test("expired session returns to explicit List login, not remembered Radar", async () => {
    const h = harness(async () => ({ ok: false, status: 401 }));
    await tick();
    assert.ok(h.redirects.length > 0);
    assert.ok(h.redirects.every(url => url === "/turfradar/?view=list"));
});

test("legacy saved Nearest filter does not inflate the List filter badge", () => {
    const listSource = fs.readFileSync(path.join(__dirname, "../frontend/app.js"), "utf8");
    const inputs = ["unique", "assist", "untaken", "ftt", "newArea", "newRegion", "newCountry"]
        .map(key => ({ dataset: { listFilter: key } }));
    const context = {
        window: { addEventListener() {} },
        document: { addEventListener() {}, querySelectorAll: () => inputs },
        localStorage: {}, Intl,
    };
    vm.createContext(context);
    vm.runInContext(listSource + `
        elements["list-filter-count"] = {};
        renderListFilterControls({ unique: true, nearest: true });
        globalThis.badge = elements["list-filter-count"].textContent;
    `, context);
    assert.equal(context.badge, "1");
});
