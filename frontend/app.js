"use strict";

// -----------------------------------------------------------------------------
// Configuration and application state
// -----------------------------------------------------------------------------
const API_BASE = "/turfradar/api";
const AUTO_REFRESH_MS = 30_000;
const CLAIM_POLL_MS = 3_000;
const CHALLENGE_KEY = "turfradar-login-challenge";
const SETTINGS_VISIBLE_KEY = "turfradar-settings-visible";
const AUTO_REFRESH_KEY = "turfradar-auto-refresh";
const MAP_TARGET_KEY = "turfradar-map-target";
const MAP_MODE_KEY = "turfradar-map-mode";
const LAST_VIEW_KEY = "turfradar-last-view";
const LIST_FILTERS_KEY = "turfradar-view-filters-list";
const COUNTRY_DISPLAY_NAMES = new Intl.DisplayNames(["sv-SE"], { type: "region" });

const elements = {};
let refreshTimer = null;
let claimTimer = null;
let deferredInstallPrompt = null;

window.addEventListener("beforeinstallprompt", event => {
    event.preventDefault();
    deferredInstallPrompt = event;
});

window.addEventListener("appinstalled", () => {
    deferredInstallPrompt = null;
    if (elements["install-app"]) elements["install-app"].hidden = true;
});

const elementIds = [
    "notice", "player-count", "player-label", "zone-count", "zone-label", "zones",
    "profile-name", "profile-meta", "radar-enabled", "auto-refresh", "refresh-now",
    "enable-push", "push-status", "last-refresh", "auth-card", "auth-form",
    "auth-email", "auth-submit", "auth-status", "radar-app", "toggle-settings", "install-app",
    "push-enabled", "push-unique-players", "push-ftt", "push-untaken-zones",
    "push-assists",
    "settings-panel", "logout", "assist-candidates", "nearest-results",
    "assist-summary-divider",
    "assist-count", "assist-label",
    "untaken-zones", "radar-summary", "player-count", "player-label",
    "summary-divider", "zone-count", "zone-label", "toggle-list-filters",
    "list-filter-panel", "list-filter-count"
];

// -----------------------------------------------------------------------------
// Generic DOM and API helpers
// -----------------------------------------------------------------------------
function cacheElements() {
    for (const id of elementIds) {
        elements[id] = document.getElementById(id);
        if (!elements[id]) throw new Error(`Missing element: ${id}`);
    }
}

async function requestJson(url, options = {}) {
    let response;
    try {
        response = await fetch(url, options);
    } catch (cause) {
        const error = cause instanceof Error ? cause : new Error(String(cause));
        error.isNetworkError = true;
        throw error;
    }

    let data = null;

    try {
        data = await response.json();
    } catch {
        // Some error responses may not contain JSON.
    }

    if (!response.ok) {
        const error = new Error(data?.detail || `HTTP ${response.status}`);
        error.status = response.status;
        error.detail = data?.detail ?? null;
        throw error;
    }

    return data;
}

function append(parent, tagName, className, text) {
    const node = document.createElement(tagName);
    node.className = className;
    node.textContent = text;
    parent.appendChild(node);
    return node;
}

function plural(count, singular, pluralForm) {
    return count === 1 ? singular : pluralForm;
}

function formatDistance(metres) {
    const value = Number(metres) || 0;
    if (value < 1000) return `${Math.round(value)} m`;
    return `${(value / 1000).toLocaleString("sv-SE", { maximumFractionDigits: 1 })} km`;
}

function displayCountry(country) {
    if (!country) return "";
    if (!/^[a-z]{2}$/i.test(country)) return country;
    return COUNTRY_DISPLAY_NAMES.of(country.toUpperCase()) || country;
}

function validMapCoordinates(latitude, longitude) {
    return latitude !== null
        && latitude !== undefined
        && longitude !== null
        && longitude !== undefined
        && Number.isFinite(Number(latitude))
        && Number.isFinite(Number(longitude))
        && Math.abs(Number(latitude)) <= 90
        && Math.abs(Number(longitude)) <= 180;
}

function appendMapAction(parent, target) {
    if (!validMapCoordinates(target.latitude, target.longitude)) return null;
    const button = append(
        parent,
        "button",
        "map-action",
        target.category === "assist" ? "Visa spår på Radar" : "Visa på karta"
    );
    button.type = "button";
    button.dataset.mapTarget = JSON.stringify({
        ...target,
        latitude: Number(target.latitude),
        longitude: Number(target.longitude)
    });
    return button;
}

function formatAge(seconds) {
    if (seconds === null || seconds === undefined) return "ingen position";

    const safeSeconds = Math.max(0, Number(seconds) || 0);
    if (safeSeconds < 60) return `${safeSeconds} sek sedan`;

    const minutes = Math.floor(safeSeconds / 60);
    if (minutes < 60) return `${minutes} min sedan`;

    return `${Math.floor(minutes / 60)} h ${minutes % 60} min sedan`;
}

// -----------------------------------------------------------------------------
// View state
// -----------------------------------------------------------------------------
function showNotice(message, type = "info") {
    elements.notice.textContent = message;
    elements.notice.className = `notice ${type}`;
    elements.notice.hidden = false;
}

function clearNotice() {
    elements.notice.hidden = true;
    elements.notice.textContent = "";
    elements.notice.className = "notice";
}

async function installApp() {
    if (!deferredInstallPrompt) {
        showNotice(
            "Öppna webbläsarens meny och välj ”Installera TurfRadar” (Chrome/Edge) eller ”Lägg till på hemskärmen” (Safari).",
            "info"
        );
        return;
    }

    const installPrompt = deferredInstallPrompt;
    deferredInstallPrompt = null;

    try {
        await installPrompt.prompt();
        const choice = await installPrompt.userChoice;
        if (choice.outcome === "accepted") {
            showNotice("TurfRadar installeras som en app.", "success");
        }
    } catch (error) {
        console.error(error);
        showNotice("Installationen kunde inte startas. Prova via webbläsarens meny.", "error");
    }
}

function showAuth(message = "") {
    elements["auth-card"].hidden = false;
    elements["radar-app"].hidden = true;
    elements["auth-status"].textContent = message;
}

function showRadar() {
    elements["auth-card"].hidden = true;
    elements["radar-app"].hidden = false;
}

function setSettingsVisible(visible) {
    elements["settings-panel"].hidden = !visible;
    elements["toggle-settings"].setAttribute("aria-expanded", String(visible));
    localStorage.setItem(SETTINGS_VISIBLE_KEY, String(visible));
}

function updateRadiusButtons(radiusM, radarMode = "radius") {
    document.querySelectorAll("[data-radius]").forEach(button => {
        const active = radarMode === "radius" && Number(button.dataset.radius) === radiusM;
        button.classList.toggle("active", active);
        button.setAttribute("aria-pressed", String(active));
    });

    document.querySelectorAll('[data-mode="auto"]').forEach(button => {
        const active = radarMode === "auto";
        button.classList.toggle("active", active);
        button.setAttribute("aria-pressed", String(active));
    });
}

const DEFAULT_LIST_FILTERS = {
    unique: true,
    assist: true,
    untaken: true,
    ftt: true,
    newArea: false,
    newRegion: false,
    newCountry: false,
};

function loadListFilters() {
    try {
        const saved = JSON.parse(localStorage.getItem(LIST_FILTERS_KEY));
        if (saved && typeof saved === "object") {
            return { ...DEFAULT_LIST_FILTERS, ...saved };
        }
    } catch (error) {
        console.error(error);
    }
    return { ...DEFAULT_LIST_FILTERS };
}

function saveListFilters(filters) {
    localStorage.setItem(LIST_FILTERS_KEY, JSON.stringify(filters));
}

function renderListFilterControls(filters) {
    document.querySelectorAll("[data-list-filter]").forEach(input => {
        input.checked = Boolean(filters[input.dataset.listFilter]);
    });
    const count = Object.keys(DEFAULT_LIST_FILTERS).filter(key => Boolean(filters[key])).length;
    elements["list-filter-count"].textContent = String(count);
}

function setListFilterPanelVisible(visible) {
    elements["list-filter-panel"].hidden = !visible;
    elements["toggle-list-filters"].setAttribute("aria-expanded", String(visible));
}

// -----------------------------------------------------------------------------
// Radar rendering
// -----------------------------------------------------------------------------
function renderProfile(user) {
    elements["profile-name"].textContent = user.name;
    const rangeText = user.radarMode === "auto" ? "Auto" : `radie ${formatDistance(user.radiusM)}`;
    elements["profile-meta"].textContent = `Position ${formatAge(user.positionAgeSeconds)} · ${rangeText}`;
}

function groupZonesByOwner(zones) {
    const groups = new Map();

    for (const zone of zones) {
        const ownerName = zone.current_owner_name || "Neutral";
        const ownerId = zone.current_owner_id ?? `name:${ownerName.toLocaleLowerCase("sv-SE")}`;
        const key = String(ownerId);

        if (!groups.has(key)) {
            groups.set(key, { ownerName, zones: [] });
        }

        groups.get(key).zones.push(zone);
    }

    return [...groups.values()]
        .map(group => ({
            ...group,
            zones: group.zones.sort((a, b) => Number(a.distance_m) - Number(b.distance_m))
        }))
        .sort((a, b) => Number(a.zones[0]?.distance_m) - Number(b.zones[0]?.distance_m));
}

function renderSummary(
    groups,
    uniquePlayerZones,
    uniquePlayersEnabled,
    untakenZones,
    untakenZonesEnabled,
    assistCandidates,
    assistsEnabled
) {
    const playerCount = groups.length;
    const showZoneSummary = uniquePlayersEnabled || untakenZonesEnabled;
    const showAssistSummary = assistsEnabled && assistCandidates.length > 0;
    const showSummary = showZoneSummary || showAssistSummary;

    elements["radar-summary"].hidden = !showSummary;
    elements["player-count"].hidden = !uniquePlayersEnabled;
    elements["player-label"].hidden = !uniquePlayersEnabled;
    elements["summary-divider"].hidden = !uniquePlayersEnabled;
    elements["zone-count"].hidden = !showZoneSummary;
    elements["zone-label"].hidden = !showZoneSummary;
    elements["assist-summary-divider"].hidden = !(
        showZoneSummary && showAssistSummary
    );
    elements["assist-count"].hidden = !showAssistSummary;
    elements["assist-label"].hidden = !showAssistSummary;

    elements["player-count"].textContent = playerCount.toLocaleString("sv-SE");
    elements["player-label"].textContent = plural(playerCount, "unik turfare", "unika turfare");

    const zoneCount = untakenZonesEnabled ? untakenZones.length : uniquePlayerZones.length;
    elements["zone-count"].textContent = zoneCount.toLocaleString("sv-SE");
    elements["zone-label"].textContent = untakenZonesEnabled
        ? plural(zoneCount, "otagen zon", "otagna zoner")
        : plural(zoneCount, "zon", "zoner");
    elements["assist-count"].textContent =
        assistCandidates.length.toLocaleString("sv-SE");
    elements["assist-label"].textContent = plural(
        assistCandidates.length,
        "assistmöjlighet",
        "assistmöjligheter"
    );
}

function renderRadarResults(zones, uniquePlayersEnabled) {
    elements.zones.replaceChildren();

    if (!uniquePlayersEnabled) {
        return;
    }

    if (!zones.length) {
        append(
            elements.zones,
            "div",
            "card empty",
            "Inga unika turfare hittades inom den valda radien."
        );
        return;
    }

    const groups = groupZonesByOwner(zones);

    for (const group of groups) {
        const card = document.createElement("article");
        card.className = "card player-card";

        const header = document.createElement("div");
        header.className = "player-header";
        append(header, "div", "player-name", group.ownerName);
        append(header, "div", "player-zone-count", `${group.zones.length} ${plural(group.zones.length, "zon", "zoner")}`);
        card.appendChild(header);

        const zoneList = document.createElement("div");
        zoneList.className = "player-zones";

        for (const zone of group.zones) {
            const row = document.createElement("div");
            row.className = "zone-row";
            row.dataset.zoneId = String(zone.id);
            row.id = `zone-${zone.id}`;
            append(row, "div", "zone-name", zone.name);
            append(row, "div", "distance", formatDistance(zone.distance_m));
            zoneList.appendChild(row);
        }

        card.appendChild(zoneList);
        elements.zones.appendChild(card);
    }
}

function renderAssistCandidates(candidates, enabled) {
    const section = elements["assist-candidates"];
    section.replaceChildren();
    section.hidden = !enabled;
    if (!enabled) return;

    append(section, "h2", "settings-label assist-heading", "Assistmöjligheter");
    if (!candidates.length) {
        append(
            section,
            "div",
            "card empty",
            "Inga nya assistmöjligheter hittades inom den valda radien."
        );
        return;
    }

    for (const candidate of candidates) {
        const card = append(section, "article", "card assist-candidate", "");
        append(card, "div", "player-name", candidate.name);
        append(card, "div", "distance", formatDistance(candidate.distanceM));
        append(card, "div", "assist-candidate-note", "Ingen registrerad assist");
        appendMapAction(card, {
            objectType: "player",
            category: "assist",
            turfId: candidate.turfId,
            name: candidate.name,
            latitude: candidate.latitude,
            longitude: candidate.longitude,
            positionUpdatedAt: candidate.positionUpdatedAt,
            distanceM: candidate.distanceM
        });
    }
}

function renderUntakenZones(zones, enabled) {
    elements["untaken-zones"].replaceChildren();
    if (!enabled) return;

    append(elements["untaken-zones"], "h2", "settings-label untaken-heading", "Otagna zoner");
    if (!zones.length) {
        append(elements["untaken-zones"], "div", "card empty", "Inga otagna zoner hittades inom den valda radien.");
        return;
    }

    const card = append(elements["untaken-zones"], "article", "card player-card", "");
    const zoneList = append(card, "div", "player-zones", "");
    for (const zone of zones) {
        const row = append(zoneList, "div", "zone-row", "");
        row.dataset.zoneId = String(zone.id);
        row.id = `zone-${zone.id}`;
        const details = append(row, "div", "zone-details", "");
        const title = append(details, "div", "zone-title", "");
        append(title, "div", "zone-name", zone.name);
        if (zone.is_ftt_candidate) {
            const badge = append(title, "span", "ftt-badge", "FTT");
            badge.setAttribute("role", "img");
            badge.setAttribute("aria-label", "First To Take");
        }
        const scopes = append(details, "div", "zone-scopes", "");
        const labels = [
            ["Kommun", zone.area_name, zone.area_taken],
            ["Region", zone.region_name, zone.region_taken],
            ["Land", displayCountry(zone.effective_country), zone.country_taken]
        ];
        for (const [label, name, taken] of labels) {
            if (!name) continue;
            const tag = append(
                scopes,
                "span",
                `scope-tag ${taken ? "taken" : "untaken"}`,
                name
            );
            tag.setAttribute("role", "img");
            tag.setAttribute(
                "aria-label",
                `${label}: ${name}, ${taken ? "tagen" : "ej registrerad som tagen"}`
            );
        }
        append(row, "div", "distance", formatDistance(zone.distance_m));
        appendMapAction(row, {
            objectType: "zone",
            zoneId: zone.id,
            name: zone.name,
            latitude: zone.latitude,
            longitude: zone.longitude,
            distanceM: zone.distance_m,
            category: "untaken",
            properties: {
                untaken: true,
                ftt: Boolean(zone.is_ftt_candidate),
                newArea: Boolean(zone.area_name && !zone.area_taken),
                newRegion: Boolean(zone.region_name && !zone.region_taken),
                newCountry: Boolean(zone.effective_country && !zone.country_taken)
            }
        });
    }
}

function renderGeographyZones(zones, filters) {
    const section = elements["untaken-zones"];
    const categories = [
        ["newArea", "Ny kommun", zone => Boolean(zone.area_name && !zone.area_taken)],
        ["newRegion", "Ny region", zone => Boolean(zone.region_name && !zone.region_taken)],
        ["newCountry", "Nytt land", zone => Boolean(zone.effective_country && !zone.country_taken)],
    ].filter(([key]) => Boolean(filters[key]));

    if (!categories.length) return;

    const merged = new Map();
    for (const zone of zones) {
        const id = String(zone.id ?? zone.zoneId);
        if (!merged.has(id)) merged.set(id, zone);
    }

    for (const [key, heading, matches] of categories) {
        const matchesZones = [...merged.values()].filter(matches);
        if (!matchesZones.length) continue;
        append(section, "h2", "settings-label geography-heading", heading);
        const card = append(section, "article", "card player-card", "");
        const zoneList = append(card, "div", "player-zones", "");
        for (const zone of matchesZones) {
            const row = append(zoneList, "div", "zone-row", "");
            row.dataset.zoneId = String(zone.id ?? zone.zoneId);
            row.id = `zone-${zone.id ?? zone.zoneId}`;
            append(row, "div", "zone-name", zone.name);
            append(row, "div", "distance", formatDistance(zone.distance_m ?? zone.distanceM));
            appendMapAction(row, {
                objectType: "zone",
                zoneId: zone.id ?? zone.zoneId,
                name: zone.name,
                latitude: zone.latitude,
                longitude: zone.longitude,
                distanceM: zone.distance_m ?? zone.distanceM,
                category: key,
                properties: {
                    untaken: Boolean(zone.is_ftt_candidate === false || zone.isUntaken),
                    ftt: Boolean(zone.is_ftt_candidate),
                    newArea: Boolean(zone.area_name && !zone.area_taken),
                    newRegion: Boolean(zone.region_name && !zone.region_taken),
                    newCountry: Boolean(zone.effective_country && !zone.country_taken),
                },
            });
        }
    }
}

function renderNearestResults(nearest, enabled, zones, untakenZones, assistCandidates) {
    const section = elements["nearest-results"];
    section.replaceChildren();
    section.hidden = true;
    if (!enabled || !nearest) return;

    const visibleAssistIds = new Set(assistCandidates.map(candidate => String(candidate.turfId)));
    const visibleZoneIds = new Set([
        ...zones.map(zone => String(zone.id)),
        ...untakenZones.map(zone => String(zone.id))
    ]);
    const results = [];

    if (
        nearest.assist
        && !visibleAssistIds.has(String(nearest.assist.turfId))
    ) {
        results.push({
            type: "assist",
            label: "Assist",
            name: nearest.assist.name,
            distanceM: nearest.assist.distanceM,
            mapTarget: {
                objectType: "player",
                category: "assist",
                turfId: nearest.assist.turfId,
                name: nearest.assist.name,
                latitude: nearest.assist.latitude,
                longitude: nearest.assist.longitude,
                positionUpdatedAt: nearest.assist.positionUpdatedAt,
                distanceM: nearest.assist.distanceM
            }
        });
    }

    const zoneCategories = [
        ["untakenZone", "OTAGEN"],
        ["ftt", "FTT"],
        ["newArea", "NY KOMMUN"],
        ["newRegion", "NY REGION"],
        ["newCountry", "NYTT LAND"]
    ];
    const nearestZones = new Map();
    for (const [key, label] of zoneCategories) {
        const zone = nearest[key];
        if (!zone || visibleZoneIds.has(String(zone.zoneId))) continue;

        const id = String(zone.zoneId);
        if (!nearestZones.has(id)) {
            nearestZones.set(id, { zone, labels: [] });
        }
        nearestZones.get(id).labels.push(label);
    }

    if (!results.length && !nearestZones.size) return;

    append(section, "h2", "settings-label nearest-heading", "Närmast");
    const list = append(section, "div", "nearest-list", "");

    for (const result of results) {
        const card = append(list, "article", "card nearest-result", "");
        const details = append(card, "div", "nearest-details", "");
        append(details, "span", "nearest-badge", result.label);
        append(details, "div", "player-name", result.name);
        if (result.note) {
            append(details, "div", "nearest-note", result.note);
        }
        if (result.type === "assist") {
            append(details, "div", "assist-candidate-note", "Ingen registrerad assist");
        }
        append(card, "div", "distance", formatDistance(result.distanceM));
        if (result.mapTarget) appendMapAction(card, result.mapTarget);
    }

    for (const { zone, labels } of nearestZones.values()) {
        const card = append(list, "article", "card nearest-zone-card", "");
        card.dataset.zoneId = String(zone.zoneId);
        card.id = `zone-${zone.zoneId}`;
        const details = append(card, "div", "zone-details", "");
        const title = append(details, "div", "zone-title", "");
        append(title, "div", "zone-name", zone.name);

        if (zone.isFttCandidate || labels.includes("FTT")) {
            const badge = append(title, "span", "ftt-badge", "FTT");
            badge.setAttribute("role", "img");
            badge.setAttribute("aria-label", "First To Take");
        }

        for (const label of labels) {
            if (label !== "FTT") append(title, "span", "nearest-badge", label);
        }

        const scopes = append(details, "div", "zone-scopes", "");
        const geography = [
            ["Kommun", zone.areaName, zone.areaTaken],
            ["Region", zone.regionName, zone.regionTaken],
            ["Land", displayCountry(zone.effectiveCountry), zone.countryTaken]
        ];
        for (const [label, name, taken] of geography) {
            if (!name) continue;
            const tag = append(
                scopes,
                "span",
                `scope-tag ${taken ? "taken" : "untaken"}`,
                name
            );
            tag.setAttribute("role", "img");
            tag.setAttribute(
                "aria-label",
                `${label}: ${name}, ${taken ? "tagen" : "ej registrerad som tagen"}`
            );
        }
        append(card, "div", "distance", formatDistance(zone.distanceM));
        appendMapAction(card, {
            objectType: "zone",
            zoneId: zone.zoneId,
            name: zone.name,
            latitude: zone.latitude,
            longitude: zone.longitude,
            distanceM: zone.distanceM,
            categories: labels.map(label => ({
                "OTAGEN": "untaken",
                "FTT": "ftt",
                "NY KOMMUN": "newArea",
                "NY REGION": "newRegion",
                "NYTT LAND": "newCountry"
            })[label]),
            properties: {
                untaken: Boolean(zoneCategories.some(([key]) =>
                    key === "untakenZone" && nearest[key]?.zoneId === zone.zoneId
                )),
                ftt: Boolean(zone.isFttCandidate || labels.includes("FTT")),
                newArea: Boolean(labels.includes("NY KOMMUN")),
                newRegion: Boolean(labels.includes("NY REGION")),
                newCountry: Boolean(labels.includes("NYTT LAND"))
            }
        });
    }

    section.hidden = false;
}

function renderPositionWait() {
    if (elements.zones.querySelector(".radar-waiting")) return;

    elements["radar-summary"].hidden = true;
    elements["untaken-zones"].replaceChildren();
    elements["assist-candidates"].replaceChildren();
    elements["assist-candidates"].hidden = true;
    elements["nearest-results"].replaceChildren();
    elements["nearest-results"].hidden = true;
    elements.zones.replaceChildren();

    const card = append(
        elements.zones,
        "section",
        "card empty radar-waiting",
        ""
    );
    card.setAttribute("role", "status");
    card.setAttribute("aria-live", "polite");
    append(card, "h2", "", "TurfRadar väntar på din position");
    append(
        card,
        "p",
        "",
        "Öppna Turf och se till att du är synlig. När TurfRadar har fått din position startar radarn automatiskt."
    );
    const onboarding = document.getElementById("position-onboarding-template");
    card.appendChild(onboarding.content.cloneNode(true));
}

function highlightRequestedZone() {
    const zoneId = new URLSearchParams(window.location.search).get("highlightZone");
    if (!zoneId) return;
    const target = document.getElementById(`zone-${zoneId}`);
    if (!target) return;
    target.scrollIntoView({ behavior: "smooth", block: "center" });
    target.classList.add("highlight-zone");
    window.setTimeout(() => target.classList.remove("highlight-zone"), 4000);
}

async function loadRadar() {
    elements["refresh-now"].disabled = true;

    try {
        const data = await requestJson(`${API_BASE}/radar`);
        const zones = data.zones || [];
        const untakenZones = data.untakenZones || [];
        const assistCandidates = data.assistCandidates || [];
        const nearest = data.nearest || null;
        const listFilters = loadListFilters();
        const uniquePlayersEnabled = Boolean(listFilters.unique);
        const untakenZonesEnabled = Boolean(listFilters.untaken || listFilters.ftt);
        const assistsEnabled = Boolean(listFilters.assist);
        const nearestEnabled = Boolean(listFilters.nearest);
        const filteredUntakenZones = listFilters.untaken
            ? untakenZones
            : listFilters.ftt
                ? untakenZones.filter(zone => Boolean(zone.is_ftt_candidate))
                : [];

        elements["radar-enabled"].checked = Boolean(data.user.radarEnabled);
        elements["push-enabled"].checked = Boolean(data.user.pushEnabled);
        elements["push-unique-players"].checked = Boolean(data.user.pushUniquePlayers);
        elements["push-ftt"].checked = Boolean(data.user.pushFtt);
        elements["push-untaken-zones"].checked = Boolean(data.user.pushUntakenZones);
        elements["push-assists"].checked = Boolean(data.user.pushAssists);
        updateRadiusButtons(data.user.radiusM, data.user.radarMode);
        renderProfile(data.user);
        renderSummary(
            groupZonesByOwner(zones),
            zones,
            uniquePlayersEnabled,
            untakenZones,
            untakenZonesEnabled,
            assistCandidates,
            assistsEnabled
        );
        renderRadarResults(zones, uniquePlayersEnabled);
        renderUntakenZones(filteredUntakenZones, untakenZonesEnabled);
        renderGeographyZones(
            [
                ...zones,
                ...untakenZones,
                ...Object.values(nearest || {})
                    .filter(zone => zone && zone.zoneId)
                    .map(zone => ({
                        id: zone.zoneId,
                        zoneId: zone.zoneId,
                        name: zone.name,
                        latitude: zone.latitude,
                        longitude: zone.longitude,
                        distance_m: zone.distanceM,
                        distanceM: zone.distanceM,
                        area_name: zone.areaName,
                        region_name: zone.regionName,
                        effective_country: zone.effectiveCountry,
                        area_taken: zone.areaTaken,
                        region_taken: zone.regionTaken,
                        country_taken: zone.countryTaken,
                        is_ftt_candidate: zone.isFttCandidate,
                    })),
            ],
            listFilters
        );
        renderAssistCandidates(assistCandidates, assistsEnabled);
        renderNearestResults(nearest, nearestEnabled, zones, filteredUntakenZones, assistCandidates);
        elements["last-refresh"].textContent = new Date().toLocaleTimeString("sv-SE");
        highlightRequestedZone();
    } catch (error) {
        if (error.status === 401 || /401|authenticated|session/i.test(error.message)) {
            showAuth("Sessionen saknas eller har gått ut. Logga in igen.");
            return;
        }

        if (error.status === 409 && error.detail === "No known position") {
            renderPositionWait();
            return;
        }

        elements.zones.replaceChildren();
        const message = error.isNetworkError
            ? "Kunde inte ansluta till TurfRadar. Kontrollera internetanslutningen."
            : error.status >= 500
                ? "TurfRadar har ett serverfel just nu. Försök igen om en stund."
                : "Kunde inte läsa TurfRadar API.";
        append(elements.zones, "div", "card error", message);
        console.error(error);
    } finally {
        elements["refresh-now"].disabled = false;
    }
}

// -----------------------------------------------------------------------------
// User settings and push notifications
// -----------------------------------------------------------------------------
async function updateSettings(payload) {
    return requestJson(`${API_BASE}/settings`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
    });
}

function configureAutoRefresh() {
    if (refreshTimer) clearInterval(refreshTimer);
    refreshTimer = elements["auto-refresh"].checked
        ? setInterval(loadRadar, AUTO_REFRESH_MS)
        : null;
}

function urlBase64ToUint8Array(value) {
    const padding = "=".repeat((4 - value.length % 4) % 4);
    const base64 = (value + padding).replace(/-/g, "+").replace(/_/g, "/");
    return Uint8Array.from([...atob(base64)].map(char => char.charCodeAt(0)));
}

async function enablePushNotifications() {
    if (!("Notification" in window) || !("serviceWorker" in navigator)) {
        elements["push-status"].textContent = "Den här webbläsaren stödjer inte pushnotiser";
        return;
    }

    elements["enable-push"].disabled = true;
    elements["push-status"].textContent = "Aktiverar notiser...";

    try {
        if (await Notification.requestPermission() !== "granted") {
            elements["push-status"].textContent = "Notiser tilläts inte";
            elements["enable-push"].disabled = false;
            return;
        }

        const registration = await navigator.serviceWorker.ready;
        const key = await requestJson(`${API_BASE}/push/public-key`);
        let subscription = await registration.pushManager.getSubscription();

        if (!subscription) {
            subscription = await registration.pushManager.subscribe({
                userVisibleOnly: true,
                applicationServerKey: urlBase64ToUint8Array(key.publicKey)
            });
        }

        await requestJson(`${API_BASE}/push/subscribe`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(subscription.toJSON())
        });

        elements["push-status"].textContent = "Notiser aktiverade";
        elements["enable-push"].textContent = "Notiser aktiverade";
    } catch (error) {
        console.error(error);
        elements["push-status"].textContent = "Kunde inte aktivera notiser";
        elements["enable-push"].disabled = false;
    }
}

// -----------------------------------------------------------------------------
// Passwordless authentication
// -----------------------------------------------------------------------------
function generateChallenge() {
    const bytes = new Uint8Array(32);
    crypto.getRandomValues(bytes);
    return Array.from(bytes, byte => byte.toString(16).padStart(2, "0")).join("");
}

async function checkSession() {
    try {
        await requestJson(`${API_BASE}/auth/me`);
        return true;
    } catch {
        return false;
    }
}

async function claimChallenge(challenge) {
    const result = await requestJson(`${API_BASE}/auth/claim`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ challenge })
    });

    if (!result.authenticated) return false;

    localStorage.removeItem(CHALLENGE_KEY);
    if (claimTimer) clearInterval(claimTimer);
    claimTimer = null;
    clearNotice();
    showRadar();
    await loadRadar();
    return true;
}

function startClaimPolling(challenge) {
    if (claimTimer) clearInterval(claimTimer);
    elements["auth-status"].textContent = "Kolla din e-post. TurfRadar väntar på verifiering...";

    const attempt = async () => {
        try {
            await claimChallenge(challenge);
        } catch (error) {
            if (/expired|claimed|not found/i.test(error.message)) {
                clearInterval(claimTimer);
                claimTimer = null;
                localStorage.removeItem(CHALLENGE_KEY);
                showAuth("Verifieringen gick inte att slutföra. Begär en ny länk.");
            }
        }
    };

    attempt();
    claimTimer = setInterval(attempt, CLAIM_POLL_MS);
}

async function handleRegistration(event) {
    event.preventDefault();
    const email = elements["auth-email"].value.trim().toLowerCase();
    if (!email) return;

    const challenge = generateChallenge();
    localStorage.setItem(CHALLENGE_KEY, challenge);
    elements["auth-submit"].disabled = true;
    elements["auth-status"].textContent = "Skickar verifieringslänk...";

    try {
        await requestJson(`${API_BASE}/register`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ email, challenge })
        });
        startClaimPolling(challenge);
    } catch (error) {
        localStorage.removeItem(CHALLENGE_KEY);
        elements["auth-status"].textContent = error.message;
        elements["auth-submit"].disabled = false;
    }
}

async function handleEmailVerification() {
    const url = new URL(location.href);
    const token = url.searchParams.get("verify");
    if (!token) return;

    url.searchParams.delete("verify");
    history.replaceState({}, document.title, `${url.pathname}${url.search}${url.hash}`);
    showNotice("Verifierar ditt TurfRadar-konto...", "info");

    try {
        const result = await requestJson(`${API_BASE}/auth/verify?token=${encodeURIComponent(token)}`);
        showNotice(`Välkommen ${result.turfName}! E-posten är verifierad. Återgå till TurfRadar-appen så loggas du in där.`, "success");
    } catch {
        showNotice("Verifieringslänken kunde inte användas. Den kan ha gått ut eller redan ha använts.", "error");
    }
}

async function logout() {
    try {
        await requestJson(`${API_BASE}/auth/logout`, { method: "POST" });
    } catch (error) {
        console.error(error);
    }

    localStorage.removeItem(CHALLENGE_KEY);
    if (claimTimer) clearInterval(claimTimer);
    if (refreshTimer) clearInterval(refreshTimer);
    claimTimer = refreshTimer = null;
    clearNotice();
    elements["auth-email"].value = "";
    elements["auth-submit"].disabled = false;
    showAuth("Du är utloggad.");
}

// -----------------------------------------------------------------------------
// Event binding and startup
// -----------------------------------------------------------------------------
function bindEvents() {
    elements["auth-form"].addEventListener("submit", handleRegistration);
    elements["toggle-list-filters"].addEventListener("click", () => {
        setListFilterPanelVisible(elements["list-filter-panel"].hidden);
    });
    document.querySelectorAll("[data-list-filter]").forEach(input => {
        input.addEventListener("change", () => {
            const filters = loadListFilters();
            filters[input.dataset.listFilter] = input.checked;
            saveListFilters(filters);
            renderListFilterControls(filters);
            loadRadar();
        });
    });
    document.addEventListener("click", event => {
        if (!(event.target instanceof Element)) return;
        const button = event.target.closest("[data-map-target]");
        if (!button) return;

        let target;
        try {
            target = JSON.parse(button.dataset.mapTarget);
        } catch {
            showNotice("Kartmålet kunde inte läsas. Uppdatera sidan och försök igen.", "error");
            return;
        }

        if (
            !target
            || !["player", "zone"].includes(target.objectType)
            || !validMapCoordinates(target.latitude, target.longitude)
        ) {
            showNotice("Kartmålet saknar en giltig position.", "error");
            return;
        }

        try {
            sessionStorage.setItem(MAP_TARGET_KEY, JSON.stringify({
                ...target,
                selectedAt: new Date().toISOString()
            }));
            const mapMode = target.category === "assist" ? "radar" : "explore";
            sessionStorage.setItem(MAP_MODE_KEY, mapMode);
        } catch (error) {
            console.error(error);
            showNotice("Kartläget kunde inte sparas i den här webbläsaren.", "error");
            return;
        }

        const mapMode = target.category === "assist" ? "radar" : "explore";
        window.location.assign(`/turfradar/map.html?view=${mapMode}`);
    });

    document.querySelectorAll("[data-radius]").forEach(button => {
        button.addEventListener("click", async () => {
            button.disabled = true;
            try {
                await updateSettings({ radiusM: Number(button.dataset.radius), radarMode: "radius" });
                await loadRadar();
            } finally {
                button.disabled = false;
            }
        });
    });
    document.querySelectorAll('[data-mode="auto"]').forEach(button => {
        button.addEventListener("click", async () => {
            button.disabled = true;
            try {
                await updateSettings({ radarMode: "auto" });
                await loadRadar();
            } finally {
                button.disabled = false;
            }
        });
    });

    elements["radar-enabled"].addEventListener("change", async () => {
        const enabled = elements["radar-enabled"].checked;
        try {
            await updateSettings({ radarEnabled: enabled });
            await loadRadar();
        } catch {
            elements["radar-enabled"].checked = !enabled;
        }
    });

    elements["push-enabled"].addEventListener("change", async () => {
        const enabled = elements["push-enabled"].checked;
        try {
            await updateSettings({ pushEnabled: enabled });
            await loadRadar();
        } catch {
            elements["push-enabled"].checked = !enabled;
        }
    });

    elements["push-unique-players"].addEventListener("change", async () => {
        const enabled = elements["push-unique-players"].checked;
        try {
            await updateSettings({ pushUniquePlayers: enabled });
            await loadRadar();
        } catch {
            elements["push-unique-players"].checked = !enabled;
        }
    });

    elements["push-ftt"].addEventListener("change", async () => {
        const enabled = elements["push-ftt"].checked;
        try {
            await updateSettings({ pushFtt: enabled });
            await loadRadar();
        } catch {
            elements["push-ftt"].checked = !enabled;
        }
    });

    elements["push-untaken-zones"].addEventListener("change", async () => {
        const enabled = elements["push-untaken-zones"].checked;
        try {
            await updateSettings({ pushUntakenZones: enabled });
            await loadRadar();
        } catch {
            elements["push-untaken-zones"].checked = !enabled;
        }
    });

    elements["push-assists"].addEventListener("change", async () => {
        const enabled = elements["push-assists"].checked;
        try {
            await updateSettings({ pushAssists: enabled });
            await loadRadar();
        } catch {
            elements["push-assists"].checked = !enabled;
        }
    });

    elements["auto-refresh"].addEventListener("change", () => {
        localStorage.setItem(AUTO_REFRESH_KEY, String(elements["auto-refresh"].checked));
        configureAutoRefresh();
    });

    elements["refresh-now"].addEventListener("click", loadRadar);
    elements["enable-push"].addEventListener("click", enablePushNotifications);
    elements["install-app"].addEventListener("click", installApp);
    elements["toggle-settings"].addEventListener("click", () => {
        setSettingsVisible(elements["settings-panel"].hidden);
    });
    elements.logout.addEventListener("click", logout);
}

async function initialize() {
    cacheElements();
    bindEvents();

    if (
        window.matchMedia?.("(display-mode: standalone)").matches
        || navigator.standalone === true
    ) {
        elements["install-app"].hidden = true;
    }

    renderListFilterControls(loadListFilters());

    const savedAutoRefresh = localStorage.getItem(AUTO_REFRESH_KEY);
    if (savedAutoRefresh !== null) {
        elements["auto-refresh"].checked = savedAutoRefresh === "true";
    }

    setSettingsVisible(localStorage.getItem(SETTINGS_VISIBLE_KEY) === "true");
    configureAutoRefresh();

    if ("serviceWorker" in navigator) {
        try {
            await navigator.serviceWorker.register("/turfradar/service-worker.js");
        } catch (error) {
            console.error(error);
        }
    }

    await handleEmailVerification();

    if (await checkSession()) {
        const lastView = localStorage.getItem(LAST_VIEW_KEY);
        const requestedView = new URL(location.href).searchParams.get("view");
        const requestedSettings = new URL(location.href).searchParams.get("settings") === "1";
        if (requestedView === "list") {
            localStorage.setItem(LAST_VIEW_KEY, "list");
        } else if (requestedSettings) {
            localStorage.setItem(LAST_VIEW_KEY, "list");
        } else if (!requestedView && (lastView === "radar" || lastView === "explore")) {
            window.location.replace("/turfradar/map.html?view=radar");
            return;
        }
        showRadar();
        if (requestedSettings) setSettingsVisible(true);
        await loadRadar();
        return;
    }

    showAuth();
    const pendingChallenge = localStorage.getItem(CHALLENGE_KEY);
    if (pendingChallenge) startClaimPolling(pendingChallenge);
}

document.addEventListener("DOMContentLoaded", initialize);
