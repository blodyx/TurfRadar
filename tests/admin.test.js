const assert = require("node:assert/strict");
const test = require("node:test");
const { filterPlayers, comparePlayers } = require("../frontend/admin.js");

const players = [
    { turf_name: "Åsa", turf_user_id: 123, imported_ut: true, imported_zones: true, last_active_age_seconds: 4 },
    { turf_name: "Åse", turf_user_id: 124, imported_zones: true, last_active_age_seconds: null },
    { turf_name: "Else", turf_user_id: 456, assists: 3, last_active_age_seconds: 8 },
];

test("player search combines normalized name or Turf-ID with the import filter", () => {
    assert.deepEqual(filterPlayers(players, " åS ", "imported_ut"), [players[0]]);
    assert.deepEqual(filterPlayers(players, "124", "imported_zones"), [players[1]]);
    assert.deepEqual(filterPlayers(players, "", "none"), [players[2]]);
    assert.deepEqual(filterPlayers(players, "456", "imported_assists"), []);
});

test("unknown activity always sorts last", () => {
    assert.deepEqual([...players].sort((a, b) => comparePlayers(a, b, "last_active_age_seconds", -1)),
        [players[2], players[0], players[1]]);
});
