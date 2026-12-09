const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

const frontend = path.join(__dirname, "../frontend");
const mapSource = fs.readFileSync(path.join(frontend, "map.js"), "utf8");
const mapHtml = fs.readFileSync(path.join(frontend, "map.html"), "utf8");
const listSource = fs.readFileSync(path.join(frontend, "app.js"), "utf8");

test("the map defaults to radar and only selected non-assist targets enter explore", () => {
    assert.match(mapSource, /const requestedView = new URL\(location\.href\)\.searchParams\.get\("view"\)/);
    assert.match(mapSource, /target\.category !== "assist"/);
    assert.match(mapSource, /return "radar";/);
});

test("manual drag and zoom enter explore while programmatic moves are suppressed", () => {
    assert.match(mapSource, /map\.on\("dragstart"/);
    assert.match(mapSource, /map\.on\("zoomstart"/);
    assert.match(mapSource, /manualMoveDetected = true/);
    assert.match(mapSource, /const wasProgrammaticMove = Date\.now\(\) < programmaticMoveUntil/);
    assert.match(mapSource, /setMapMode\("explore"\)/);
    assert.match(mapSource, /runProgrammaticMove\(\(\) =\> \{\s*map\.setView/);
    assert.match(mapSource, /runProgrammaticMove\(\(\) =\> \{\s*map\.fitBounds/);
    assert.match(mapSource, /runProgrammaticMove\(\(\) =\> \{\s*map\.panTo/);
    assert.match(mapSource, /map\.setView\(/);
    assert.match(mapSource, /map\.fitBounds\(/);
    assert.match(mapSource, /map\.panTo\(/);
});

test("explore exposes return-to-radar and selected targets keep their popup", () => {
    assert.match(mapHtml, /id="return-to-radar"[^>]*>Återgå till radar</);
    assert.match(mapSource, /marker\.openPopup\(\)/);
    assert.match(mapSource, /returnToRadarButton\.addEventListener/);
    assert.match(mapSource, /setMapMode\("radar"\)/);
});

test("manual map mode navigation is removed and list links preserve their target mode", () => {
    assert.doesNotMatch(mapHtml, /id="nav-radar"|id="nav-explore"/);
    assert.doesNotMatch(mapHtml, /map\.html\?view=(radar|explore)/);
    assert.match(listSource, /target\.category === "assist" \? "radar" : "explore"/);
});

test("explore result summary is below the map and compact", () => {
    const mapIndex = mapHtml.indexOf('id="radar-map"');
    const summaryIndex = mapHtml.indexOf('id="explore-summary"');
    assert.ok(mapIndex >= 0);
    assert.ok(summaryIndex > mapIndex);
    assert.match(mapSource, /\.filter\(\(\[, value\]\) =\> Number\(value\?\.count \|\| 0\) > 0\)/);
    assert.match(mapSource, /Inga valda möjligheter hittades i kartområdet/);
    assert.match(mapSource, /Fler träffar finns i området\. Zooma in för att se dem/);
});

test("return-to-radar uses the stable status row and settings are shared", () => {
    assert.match(mapHtml, /<div class="map-status-right">[\s\S]*id="return-to-radar"/);
    const listHtml = fs.readFileSync(path.join(frontend, "index.html"), "utf8");
    assert.match(mapHtml, /id="map-settings-toggle"[^>]+href="\/turfradar\/settings\.html"/);
    assert.match(listHtml, /id="toggle-settings"[^>]+href="\/turfradar\/settings\.html"/);
    assert.doesNotMatch(mapSource, /function updateMapSettings/);
});

test("list and map filters use the shared interest order and preserve separate keys", () => {
    const listHtml = fs.readFileSync(path.join(frontend, "index.html"), "utf8");
    const labels = ["UT", "Assist", "Otagna zoner", "FTT", "Ny kommun", "Ny region", "Nytt land"];
    let previous = -1;
    for (const label of labels) {
        const index = listHtml.indexOf(`>${label}<`);
        assert.ok(index > previous, `missing or out-of-order list filter: ${label}`);
        previous = index;
    }
    assert.match(mapSource, /\["unique", "UT"\]/);
    assert.match(mapSource, /\["assist", "Assist"\]/);
    assert.match(mapSource, /RADAR_FILTERS_KEY/);
    assert.match(mapSource, /EXPLORE_FILTERS_KEY/);
});

test("Nearest is no longer a List filter and is reachable on Profile from both views", () => {
    const listHtml = fs.readFileSync(path.join(frontend, "index.html"), "utf8");
    const profileHtml = fs.readFileSync(path.join(frontend, "profile.html"), "utf8");
    assert.doesNotMatch(listHtml, /data-list-filter="nearest"/);
    assert.match(listHtml, /href="\/turfradar\/profile\.html">Profil</);
    assert.match(mapHtml, /href="\/turfradar\/profile\.html">Profil</);
    assert.match(profileHtml, /id="refresh-nearest"/);
});

test("list geography filters are independent and preserve existing filter defaults", () => {
    assert.match(listSource, /newArea: false/);
    assert.match(listSource, /newRegion: false/);
    assert.match(listSource, /newCountry: false/);
    assert.match(listSource, /\{ \.\.\.DEFAULT_LIST_FILTERS, \.\.\.saved \}/);
    assert.match(listSource, /function renderGeographyZones/);
    assert.match(listSource, /zone =\> Boolean\(zone\.area_name && !zone\.area_taken\)/);
    assert.match(listSource, /zone =\> Boolean\(zone\.region_name && !zone\.region_taken\)/);
    assert.match(listSource, /zone =\> Boolean\(zone\.effective_country && !zone\.country_taken\)/);
});

test("radar navigation name and full search-area fitting are implemented", () => {
    const indexHtml = fs.readFileSync(path.join(frontend, "index.html"), "utf8");
    const helpHtml = fs.readFileSync(path.join(frontend, "help.html"), "utf8");
    const importHtml = fs.readFileSync(path.join(frontend, "import.html"), "utf8");
    const mapHtml = fs.readFileSync(path.join(frontend, "map.html"), "utf8");
    assert.match(indexHtml, />Radar<\/a>/);
    assert.match(helpHtml, />Radar<\/a>/);
    assert.match(importHtml, />Radar<\/a>/);
    assert.match(mapHtml, /<title>Radar - TurfRadar<\/title>/);
    assert.match(mapSource, /function fitRadarToSearchArea/);
    assert.match(mapSource, /map\.fitBounds\(bounds\.pad\(0\.12\)/);
    assert.match(mapSource, /function radarViewportSignature/);
    assert.match(mapSource, /manualNavigationUntil = 0/);
    assert.match(mapSource, /fitRadarToSearchArea\(latestRadarData, true\)/);
});
