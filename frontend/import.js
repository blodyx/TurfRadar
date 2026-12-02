"use strict";

const API_BASE = "/turfradar/api";
const state = { pages: 0, rows: new Map() };
const el = {};
const DATE_RE = /^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}$/;
const INT_RE = /^[−-]?\d[\d\s]*$/;
const HISTORY_SECTIONS = [
    { buttonId: "toggle-tvt", panelId: "tvt-panel", storageKey: "turfradar-history-tvt-visible" },
    { buttonId: "toggle-untaken", panelId: "untaken-panel", storageKey: "turfradar-history-untaken-visible" },
    { buttonId: "toggle-assist", panelId: "assist-panel", storageKey: "turfradar-history-assist-visible" },
];

function cacheElements() {
    for (const id of ["toggle-tvt","tvt-panel","toggle-untaken","untaken-panel","toggle-assist","assist-panel","load-geography-history","geography-load-message","current-status","assist-total","assist-unique-turfers","assist-unique-zones","assist-registered-players","assist-observed-relations","assist-manual-relations","assist-list","assist-names","import-assists","assist-import-message","assist-failed-details","assist-failed-list","assist-bookmarklet","copy-assist-bookmarklet","assist-bookmarklet-message","turfa-data","add-page","clear-import","parse-message","page-count","row-count","taken-count","take-total","preview-note","preview-body","import-data","import-message","unresolved-details","unresolved-list"]) {
        el[id] = document.getElementById(id);
    }
}

function setHistorySectionVisible(section, visible) {
    const button = el[section.buttonId];
    el[section.panelId].hidden = !visible;
    button.setAttribute("aria-expanded", String(visible));
    button.querySelector(".history-toggle-label").textContent = visible ? "Dölj" : "Visa";
    localStorage.setItem(section.storageKey, String(visible));
}

function setupHistorySections() {
    for (const section of HISTORY_SECTIONS) {
        const button = el[section.buttonId];
        setHistorySectionVisible(section, localStorage.getItem(section.storageKey) === "true");
        button.addEventListener("click", () => {
            setHistorySectionVisible(section, el[section.panelId].hidden);
        });
    }
}

function parseInteger(value) {
    const normalized = value.replace(/\s/g, "").replace("−", "-");
    return Number.parseInt(normalized, 10);
}

function normalizeLines(text) {
    return text
        .replace(/\r/g, "")
        .replace(/\t/g, "\n")
        .split("\n")
        .map(line => line.replace(/\u00a0/g, " ").trim())
        .filter(Boolean);
}

function looksLikeName(value) {
    return value && !DATE_RE.test(value) && value.length <= 80;
}

function parseTurfaPage(text) {
    const lines = normalizeLines(text);
    const rows = [];

    for (let i = 0; i < lines.length - 3; i += 1) {
        if (!/^\d+$/.test(lines[i])) continue;
        if (!looksLikeName(lines[i + 1])) continue;
        if (!INT_RE.test(lines[i + 2])) continue;
        if (!DATE_RE.test(lines[i + 3])) continue;

        const name = lines[i + 1];
        const takes = parseInteger(lines[i + 2]);
        if (!Number.isFinite(takes) || takes < 0) continue;

        let firstTake = null;
        if (takes > 0 && DATE_RE.test(lines[i + 4] || "")) {
            firstTake = lines[i + 4].replace(" ", "T") + ":00+00:00";
        }

        rows.push({ name, takes, firstTake });
    }

    return rows;
}

function addRows(rows) {
    for (const row of rows) {
        const key = row.name.normalize("NFKC").trim().toLocaleLowerCase("sv-SE");
        const existing = state.rows.get(key);
        if (!existing || row.takes > existing.takes) state.rows.set(key, row);
    }
}

function render() {
    const rows = [...state.rows.values()].sort((a, b) => b.takes - a.takes || a.name.localeCompare(b.name, "sv"));
    const taken = rows.filter(row => row.takes > 0);
    const total = taken.reduce((sum, row) => sum + row.takes, 0);

    el["page-count"].textContent = state.pages.toLocaleString("sv-SE");
    el["row-count"].textContent = rows.length.toLocaleString("sv-SE");
    el["taken-count"].textContent = taken.length.toLocaleString("sv-SE");
    el["take-total"].textContent = total.toLocaleString("sv-SE");
    el["import-data"].disabled = taken.length === 0;
    el["preview-note"].textContent = taken.length ? `Visar ${Math.min(taken.length, 200)} av ${taken.length}` : "Inga sidor tillagda";
    el["preview-body"].replaceChildren();

    for (const row of taken.slice(0, 200)) {
        const tr = document.createElement("tr");
        for (const value of [row.name, row.takes.toLocaleString("sv-SE"), row.firstTake ? row.firstTake.slice(0, 10) : "-"]) {
            const td = document.createElement("td");
            td.textContent = value;
            tr.appendChild(td);
        }
        el["preview-body"].appendChild(tr);
    }
}

async function requestJson(url, options = {}) {
    const response = await fetch(url, options);
    let data = null;
    try { data = await response.json(); } catch { data = null; }
    if (!response.ok) throw new Error(data?.detail || `HTTP ${response.status}`);
    return data;
}

function formatAssistDate(value) {
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "Okänd tid";
    return date.toLocaleString("sv-SE", {
        day: "numeric",
        month: "short",
        hour: "2-digit",
        minute: "2-digit",
    });
}

function renderAssistHistory(assistHistory) {
    const summary = assistHistory.summary;
    const formatCount = value => Number(value || 0).toLocaleString("sv-SE");
    el["assist-total"].textContent = formatCount(summary.totalAssists);
    el["assist-unique-turfers"].textContent = formatCount(summary.uniqueAssistedTurfers);
    el["assist-unique-zones"].textContent = formatCount(summary.uniqueAssistZones);
    el["assist-registered-players"].textContent = formatCount(summary.totalAssistedPlayers);
    el["assist-observed-relations"].textContent = formatCount(summary.observedRelations);
    el["assist-manual-relations"].textContent = formatCount(summary.manualRelations);
    el["assist-list"].replaceChildren();

    if (!assistHistory.recentAssists.length) {
        const empty = document.createElement("p");
        empty.className = "assist-empty";
        empty.textContent = "Inga assists har observerats ännu.";
        el["assist-list"].appendChild(empty);
        return;
    }

    for (const assist of assistHistory.recentAssists) {
        const item = document.createElement("article");
        item.className = "assist-row";

        const title = document.createElement("strong");
        title.textContent = `Assisterade ${assist.assistedTurferName || `Turfare ${assist.assistedTurferId}`}`;
        item.appendChild(title);

        const detail = document.createElement("p");
        detail.textContent = `${assist.zoneName || `Zon ${assist.zoneId}`} · ${formatAssistDate(assist.assistedAt)}`;
        item.appendChild(detail);

        el["assist-list"].appendChild(item);
    }
}

async function loadStatus() {
    try {
        const status = await requestJson(`${API_BASE}/import/turfa/status`);
        renderAssistHistory(status.assists);
        if (status.importedPlayers > 0) {
            const when = status.lastImportedAt ? new Date(status.lastImportedAt).toLocaleString("sv-SE") : "okänd tid";
            el["current-status"].classList.add("success");
            el["current-status"].textContent = `Tidigare import: ${status.importedPlayers.toLocaleString("sv-SE")} turfare, ${status.importedTakes.toLocaleString("sv-SE")} takes. Senast ${when}.`;
        } else {
            el["current-status"].textContent = "Du har inte importerat någon historik från Turfa ännu.";
        }
    } catch (error) {
        if (/401|authenticated|session/i.test(error.message)) {
            location.href = "/turfradar/";
            return;
        }
        el["current-status"].textContent = "Kunde inte läsa importstatus.";
        el["assist-list"].textContent = "Kunde inte läsa assist-historik.";
    }
}

async function importAssistNames() {
    const names = el["assist-names"].value
        .split(/\r?\n/)
        .map(name => name.trim())
        .filter(Boolean);

    if (!names.length) {
        el["assist-import-message"].className = "message error";
        el["assist-import-message"].textContent = "Skriv eller klistra in minst ett spelarnamn.";
        return;
    }

    const button = el["import-assists"];
    button.disabled = true;
    el["assist-import-message"].className = "message";
    el["assist-import-message"].textContent = `Slår upp ${names.length.toLocaleString("sv-SE")} namn...`;

    try {
        const result = await requestJson(`${API_BASE}/import/assists`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ names }),
        });

        const details = [];
        if (result.alreadyKnownCount) {
            details.push(`${result.alreadyKnownCount.toLocaleString("sv-SE")} fanns redan`);
        }
        if (result.failedCount) {
            details.push(`${result.failedCount.toLocaleString("sv-SE")} kunde inte hittas`);
        }
        el["assist-import-message"].className = "message success";
        el["assist-import-message"].textContent =
            `${result.addedCount.toLocaleString("sv-SE")} spelare lades till i din assisthistorik.` +
            (details.length ? ` ${details.join(", ")}.` : "");

        el["assist-failed-list"].replaceChildren();
        if (result.failedNames.length) {
            el["assist-failed-details"].hidden = false;
            for (const name of result.failedNames) {
                const item = document.createElement("li");
                item.textContent = name;
                el["assist-failed-list"].appendChild(item);
            }
        } else {
            el["assist-failed-details"].hidden = true;
        }

        await loadStatus();
    } catch (error) {
        el["assist-import-message"].className = "message error";
        el["assist-import-message"].textContent =
            `Assisthistoriken kunde inte importeras: ${error.message}`;
    } finally {
        button.disabled = false;
    }
}

function addPage() {
    const text = el["turfa-data"].value;
    if (!text.trim()) {
        el["parse-message"].className = "message error";
        el["parse-message"].textContent = "Klistra in en sida från Turfa först.";
        return;
    }

    const parsed = parseTurfaPage(text);
    if (!parsed.length) {
        el["parse-message"].className = "message error";
        el["parse-message"].textContent = "Jag kunde inte läsa tabellen. Kopiera hela tabellen från Turfer vs Turfer och försök igen.";
        return;
    }

    const positives = parsed.filter(row => row.takes > 0).length;
    addRows(parsed);
    state.pages += 1;
    el["turfa-data"].value = "";
    el["parse-message"].className = "message success";
    el["parse-message"].textContent = `Sida ${state.pages} tillagd: ${parsed.length} turfare, ${positives} som du har tagit från.`;
    render();
}

function clearImport() {
    state.pages = 0;
    state.rows.clear();
    el["turfa-data"].value = "";
    el["parse-message"].textContent = "";
    el["import-message"].textContent = "";
    el["unresolved-details"].hidden = true;
    render();
}

async function importData() {
    const rows = [...state.rows.values()].filter(row => row.takes > 0);
    if (!rows.length) return;

    el["import-data"].disabled = true;
    el["import-message"].className = "message";
    el["import-message"].textContent = `Importerar ${rows.length.toLocaleString("sv-SE")} turfare...`;

    try {
        const result = await requestJson(`${API_BASE}/import/turfa`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ rows }),
        });

        el["import-message"].className = "message success";
        el["import-message"].textContent = `Klart! ${result.imported.toLocaleString("sv-SE")} turfare finns nu i din historik.`;

        el["unresolved-list"].replaceChildren();
        if (result.unresolvedCount > 0) {
            el["unresolved-details"].hidden = false;
            for (const name of result.unresolved) {
                const li = document.createElement("li");
                li.textContent = name;
                el["unresolved-list"].appendChild(li);
            }
        } else {
            el["unresolved-details"].hidden = true;
        }
        await loadStatus();
    } catch (error) {
        el["import-message"].className = "message error";
        el["import-message"].textContent = `Det gick inte att importera historiken: ${error.message}`;
        el["import-data"].disabled = false;
    }
}

async function loadGeographyHistory() {
    const button = el["load-geography-history"];
    button.disabled = true;
    el["geography-load-message"].className = "message";
    el["geography-load-message"].textContent = "Laddar historik...";

    try {
        const result = await requestJson(
            `${API_BASE}/import/geography/load`,
            { method: "POST" }
        );
        const unmatched = result.unmatchedZones > 0
            ? ` ${result.unmatchedZones.toLocaleString("sv-SE")} zoner kunde inte matchas lokalt.`
            : "";
        el["geography-load-message"].className = "message success";
        el["geography-load-message"].textContent =
            `Klart för ${result.turfName}: ${result.matchedZones.toLocaleString("sv-SE")} zoner, ` +
            `${result.importedRegions.toLocaleString("sv-SE")} regioner och ` +
            `${result.importedCountries.toLocaleString("sv-SE")} länder importerade.${unmatched}`;
    } catch (error) {
        el["geography-load-message"].className = "message error";
        el["geography-load-message"].textContent =
            `Det gick inte att ladda historiken: ${error.message}`;
    } finally {
        button.disabled = false;
    }
}

function initialize() {
    cacheElements();
    setupHistorySections();
    el["add-page"].addEventListener("click", addPage);
    el["clear-import"].addEventListener("click", clearImport);
    el["import-data"].addEventListener("click", importData);
    el["import-assists"].addEventListener("click", importAssistNames);
    el["copy-assist-bookmarklet"].addEventListener("click", async () => {
        try {
            await navigator.clipboard.writeText(
                el["assist-bookmarklet"].getAttribute("href")
            );
            el["assist-bookmarklet-message"].textContent =
                "Bokmärkesadressen kopierad. Klistra in den i favoritens adressfält.";
        } catch {
            el["assist-bookmarklet-message"].textContent =
                "Kunde inte kopiera automatiskt. Högerklicka på länken och välj Kopiera länk.";
        }
    });
    el["load-geography-history"].addEventListener("click", loadGeographyHistory);
    render();
    loadStatus();
}

document.addEventListener("DOMContentLoaded", initialize);
