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
    "push-unique-players", "push-ftt", "push-untaken-zones",
    "settings-panel", "logout", "radar-unique-players", "radar-untaken-zones",
    "untaken-zones", "radar-summary", "player-count", "player-label",
    "summary-divider", "zone-count", "zone-label"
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
    const response = await fetch(url, options);
    let data = null;

    try {
        data = await response.json();
    } catch {
        // Some error responses may not contain JSON.
    }

    if (!response.ok) {
        throw new Error(data?.detail || `HTTP ${response.status}`);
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

function renderSummary(groups, uniquePlayerZones, uniquePlayersEnabled, untakenZones, untakenZonesEnabled) {
    const playerCount = groups.length;
    const showSummary = uniquePlayersEnabled || untakenZonesEnabled;

    elements["radar-summary"].hidden = !showSummary;
    elements["player-count"].hidden = !uniquePlayersEnabled;
    elements["player-label"].hidden = !uniquePlayersEnabled;
    elements["summary-divider"].hidden = !uniquePlayersEnabled;
    elements["zone-count"].hidden = !showSummary;
    elements["zone-label"].hidden = !showSummary;

    elements["player-count"].textContent = playerCount.toLocaleString("sv-SE");
    elements["player-label"].textContent = plural(playerCount, "unik turfare", "unika turfare");

    const zoneCount = untakenZonesEnabled ? untakenZones.length : uniquePlayerZones.length;
    elements["zone-count"].textContent = zoneCount.toLocaleString("sv-SE");
    elements["zone-label"].textContent = untakenZonesEnabled
        ? plural(zoneCount, "otagen zon", "otagna zoner")
        : plural(zoneCount, "zon", "zoner");
}

function renderRadarResults(zones, uniquePlayersEnabled, untakenZonesEnabled, untakenZones) {
    elements.zones.replaceChildren();

    if (!uniquePlayersEnabled) {
        return;
    }

    if (!zones.length) {
        const message = untakenZonesEnabled && untakenZones.length
            ? "Inga unika turfare hittades inom den valda radien."
            : "Inga Turf-möjligheter hittades inom den valda radien.";
        append(elements.zones, "div", "card empty", message);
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
            append(row, "div", "zone-name", zone.name);
            append(row, "div", "distance", formatDistance(zone.distance_m));
            zoneList.appendChild(row);
        }

        card.appendChild(zoneList);
        elements.zones.appendChild(card);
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
    }
}

async function loadRadar() {
    elements["refresh-now"].disabled = true;

    try {
        const data = await requestJson(`${API_BASE}/radar`);
        const zones = data.zones || [];
        const untakenZones = data.untakenZones || [];
        const uniquePlayersEnabled = Boolean(data.user.radarUniquePlayers);
        const untakenZonesEnabled = Boolean(data.user.radarUntakenZones);

        elements["radar-enabled"].checked = Boolean(data.user.radarEnabled);
        elements["radar-unique-players"].checked = uniquePlayersEnabled;
        elements["radar-untaken-zones"].checked = untakenZonesEnabled;
        elements["push-unique-players"].checked = Boolean(data.user.pushUniquePlayers);
        elements["push-ftt"].checked = Boolean(data.user.pushFtt);
        elements["push-untaken-zones"].checked = Boolean(data.user.pushUntakenZones);
        updateRadiusButtons(data.user.radiusM, data.user.radarMode);
        renderProfile(data.user);
        renderSummary(
            groupZonesByOwner(zones),
            zones,
            uniquePlayersEnabled,
            untakenZones,
            untakenZonesEnabled
        );
        renderRadarResults(zones, uniquePlayersEnabled, untakenZonesEnabled, untakenZones);
        renderUntakenZones(untakenZones, untakenZonesEnabled);
        elements["last-refresh"].textContent = new Date().toLocaleTimeString("sv-SE");
    } catch (error) {
        if (/401|authenticated|session/i.test(error.message)) {
            showAuth("Sessionen saknas eller har gått ut. Logga in igen.");
            return;
        }

        elements.zones.replaceChildren();
        append(elements.zones, "div", "card error", "Kunde inte läsa TurfRadar API.");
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

    elements["radar-unique-players"].addEventListener("change", async () => {
        const enabled = elements["radar-unique-players"].checked;
        try {
            await updateSettings({ radarUniquePlayers: enabled });
            await loadRadar();
        } catch {
            elements["radar-unique-players"].checked = !enabled;
        }
    });

    elements["radar-untaken-zones"].addEventListener("change", async () => {
        const enabled = elements["radar-untaken-zones"].checked;
        try {
            await updateSettings({ radarUntakenZones: enabled });
            await loadRadar();
        } catch {
            elements["radar-untaken-zones"].checked = !enabled;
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
        showRadar();
        await loadRadar();
        return;
    }

    showAuth();
    const pendingChallenge = localStorage.getItem(CHALLENGE_KEY);
    if (pendingChallenge) startClaimPolling(pendingChallenge);
}

document.addEventListener("DOMContentLoaded", initialize);
