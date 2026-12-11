const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const test = require("node:test");
const vm = require("node:vm");
const source = readFileSync(__dirname + "/../frontend/map.js", "utf8");

function section(start, end) {
    const first = source.indexOf(start);
    const last = source.indexOf(end, first + start.length);
    assert.ok(first >= 0 && last > first, start);
    return source.slice(first, last);
}

test("saved per-view filters survive; Diverse defaults off", () => {
    const storage = new Map([["r", '{"unique":false,"untaken":false}'], ["e", '{"ftt":false}']]);
    const load = vm.runInNewContext(section("const RADAR_DEFAULT_FILTERS", "    function saveViewFilters") +
        "\nloadViewFilters;", { RADAR_FILTERS_KEY: "r", EXPLORE_FILTERS_KEY: "e",
        localStorage: { getItem: key => storage.get(key) }, console });
    assert.equal(load("radar").unique, false);
    assert.equal(load("radar").diverse, false);
    assert.equal(load("explore").ftt, false);
    assert.equal(load("explore").diverse, false);
});

test("one marker carries UT, Z, FTT and D; D-only works with Z off", () => {
    const context = { loadViewFilters: () => ({ diverse: true }), validCoordinate: () => true,
        inSearchArea: () => true };
    const { mergedZoneMarkers, activeRadarCategory, activeExploreCategory } = vm.runInNewContext(
        section("function zoneFromName", "    function popupContent") +
        "\n({ mergedZoneMarkers, activeRadarCategory, activeExploreCategory });", context);
    const zone = { id: 1, name: "Test", latitude: 59, longitude: 18, is_ftt_candidate: true };
    const data = { zones: [zone], untakenZones: [zone], diverseZones: [{ ...zone, is_untaken: true },
        { ...zone, id: 2, is_ftt_candidate: false }] };
    const markers = mergedZoneMarkers(data);
    assert.equal(markers.length, 2);
    assert.deepEqual([...markers[0].badges].sort(), ["D", "FTT", "Otagen zon", "UT"]);
    assert.equal(activeRadarCategory(markers[1], { diverse: true, untaken: false }), "diverse");
    assert.equal(activeRadarCategory(markers[1], { diverse: false, untaken: true }), null);
    assert.equal(activeExploreCategory({ diverse: true }, { diverse: true, untaken: false }), "diverse");
    context.loadViewFilters = () => ({ diverse: false });
    assert.equal(mergedZoneMarkers(data).length, 1);
    assert.equal(mergedZoneMarkers(data)[0].badges.has("D"), false);
});

test("Radar ticks at 10 seconds, skips overlapping fetches and fits only changed bounds", async () => {
    const calls = [];
    const fits = [], renders = [];
    const faux = { setAttribute() {} };
    const context = {
        fetch: url => new Promise(resolve => calls.push({ url, resolve })),
        API_URL: "/turfradar/api/radar", loadViewFilters: () => ({ diverse: true }),
        mapElement: faux, modeElement: {}, ageElement: {}, updatedElement: {}, currentMode: "radar",
        initialized: false, latestRadarData: null, radarViewportSignatureValue: null,
        lastPositionSignature: null, selectedTarget: null, selectedGhostPlayerId: null,
        hideNotice() {}, formatDistance() {}, formatAge() {}, pulseSearchArea() {},
        renderPlayer() {}, renderSearchArea() {}, renderMarkers: data => renders.push(data),
        radarViewportSignature: data => String(data.user.latitude),
        fitRadarToSearchArea: data => (fits.push(data.user.latitude), true),
        centerOnPlayer: () => assert.fail("Explore must not recentre on background update"),
        showNotice: message => assert.fail(message),
    };
    const load = vm.runInNewContext(section("let radarPending", "    if (typeof L") + "\nloadRadar;", context);
    async function finish(index, latitude) {
        calls[index].resolve({ ok: true, json: async () => ({ user: { latitude, longitude: 18 } }) });
    }
    const first = load(true);
    await load(true);
    assert.equal(calls.length, 1);
    assert.match(calls[0].url, /\?includeDiverse=true$/);
    await finish(0, 59);
    await first;
    const second = load(true);
    await finish(1, 59);
    await second;
    assert.deepEqual(fits, [59]);
    context.currentMode = "explore";
    const third = load(true);
    assert.equal(calls[2].url, context.API_URL);
    await finish(2, 60);
    await third;
    assert.deepEqual(fits, [59]);
    assert.equal(renders.length, 2);
    assert.match(source, /const RADAR_REFRESH_MS = 10_000;/);
    assert.match(source, /currentMode === "radar"\) loadRadar\(true\);\s*}, RADAR_REFRESH_MS\)/);
});
