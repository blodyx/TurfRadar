const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");

const source = fs.readFileSync(path.join(__dirname, "../frontend/map.js"), "utf8");
const popup = vm.runInNewContext(
    "(" + source.slice(source.indexOf("function popupContent("), source.indexOf("    function renderMarkers(")) + ")",
    { escapeHtml: value => String(value).replaceAll("<", "&lt;"), formatDistance: value => `${value} m` },
);
const marker = { id: 1, name: "Testzon", ownerName: "<Testturfare", distanceM: 500, badges: ["UT"] };

test("UT popup gives priority to the owner, then the zone", () => {
    assert.match(popup(marker, "ut"), /<h3>&lt;Testturfare<\/h3>\s*<p>Zon: Testzon<\/p>/);
});

test("other popup types keep the zone as their heading", () => {
    assert.match(popup(marker, "ftt"), /<h3>Testzon<\/h3>/);
    assert.doesNotMatch(popup(marker, "ftt"), /Testturfare/);
});
