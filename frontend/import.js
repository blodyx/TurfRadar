"use strict";

const API_BASE = "/turfradar/api";
const state = { pages: 0, rows: new Map() };
const el = {};
const DATE_RE = /^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}$/;
const INT_RE = /^[−-]?\d[\d\s]*$/;

function cacheElements() {
    for (const id of ["current-status","turfa-data","add-page","clear-import","parse-message","page-count","row-count","taken-count","take-total","preview-note","preview-body","import-data","import-message","unresolved-details","unresolved-list"]) {
        el[id] = document.getElementById(id);
    }
}

function parseInteger(value) {
    const normalized = value.replace(/\s/g, "").replace("−", "-");
    return Number.parseInt(normalized, 10);
}

function normalizeLines(text) {
    return text
        .replace(/\r/g, "")
        .split("\n")
        .map(line => line.replace(/\u00a0/g, " ").trim())
        .filter(Boolean);
}

function looksLikeName(value) {
    return value && !DATE_RE.test(value) && !INT_RE.test(value) && value.length <= 80;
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

async function loadStatus() {
    try {
        const status = await requestJson(`${API_BASE}/import/turfa/status`);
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

function initialize() {
    cacheElements();
    el["add-page"].addEventListener("click", addPage);
    el["clear-import"].addEventListener("click", clearImport);
    el["import-data"].addEventListener("click", importData);
    render();
    loadStatus();
}

document.addEventListener("DOMContentLoaded", initialize);


// -----------------------------------------------------------------------------
// Advanced Untaken Map import
// -----------------------------------------------------------------------------
let untakenPayload = null;

function parseUntakenMapSource(text) {
    const regionMatch = text.match(/["']?region["']?\s*:\s*["']?(\d+)["']?/i);
    if (!regionMatch) throw new Error("Kunde inte hitta region-ID i MapConfig.");

    // MapConfig contains GeoJSON Point features. Extract coordinates and the
    // optional name without depending on the rest of Turfa's page markup.
    const points = [];
    const featureRe = /\{[^{}]*?"(?:name|Name)"\s*:\s*"([^"]*)"[^{}]*?"coordinates"\s*:\s*\[\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\][^{}]*?\}/gsi;
    let match;
    while ((match = featureRe.exec(text)) !== null) {
        points.push({
            name: match[1],
            longitude: Number(match[2]),
            latitude: Number(match[3])
        });
    }

    // Fallback for sources where coordinates occur before properties/name.
    if (!points.length) {
        const coordRe = /"coordinates"\s*:\s*\[\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\]/gi;
        while ((match = coordRe.exec(text)) !== null) {
            points.push({
                name: null,
                longitude: Number(match[1]),
                latitude: Number(match[2])
            });
        }
    }

    if (!points.length) throw new Error("Kunde inte hitta några otagna zoner i filen.");
    if (points.length > 10000) throw new Error("Filen innehåller fler än 10 000 zonpunkter.");

    return { regionId: Number(regionMatch[1]), points };
}

function setupUntakenImport() {
    const dataEl = document.getElementById("untaken-data");
    const previewBtn = document.getElementById("preview-untaken");
    const importBtn = document.getElementById("import-untaken");
    const resultEl = document.getElementById("untaken-result");
    if (!dataEl || !previewBtn || !importBtn || !resultEl) return;

    previewBtn.addEventListener("click", async () => {
        importBtn.disabled = true;
        untakenPayload = null;
        try {
            const payload = dataEl.dataset.canonical
                ? JSON.parse(dataEl.dataset.canonical)
                : parseUntakenMapSource(dataEl.value);
            resultEl.textContent = `Analyserar ${payload.points.length.toLocaleString("sv-SE")} otagna zoner...`;
            const response = await fetch(`${API_BASE}/import/untaken/preview`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(payload)
            });
            const result = await response.json();
            if (!response.ok) throw new Error(result.detail || `HTTP ${response.status}`);

            const percent = (result.matchRate * 100).toLocaleString("sv-SE", { maximumFractionDigits: 2 });
            resultEl.textContent = `${result.regionName}: ${result.totalZones.toLocaleString("sv-SE")} zoner totalt · ${result.submittedUntaken.toLocaleString("sv-SE")} otagna · ${result.matchedUntaken.toLocaleString("sv-SE")} matchade (${percent} %) · ${result.takenZones.toLocaleString("sv-SE")} tagna zoner beräknade.`;

            if (result.unresolved?.length) {
                resultEl.textContent += ` Omatchade (${result.submittedUntaken - result.matchedUntaken}): ${result.unresolved.join(", ")}.`;
            }

            if (result.canImport) {
                untakenPayload = payload;
                importBtn.disabled = false;
            } else {
                resultEl.textContent += " Import stoppad tills alla otagna zoner är matchade.";
            }
        } catch (error) {
            resultEl.textContent = error.message;
        }
    });

    importBtn.addEventListener("click", async () => {
        if (!untakenPayload) return;
        importBtn.disabled = true;
        resultEl.textContent = "Importerar historiskt tagna zoner...";
        try {
            const response = await fetch(`${API_BASE}/import/untaken`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(untakenPayload)
            });
            const result = await response.json();
            if (!response.ok) throw new Error(result.detail || `HTTP ${response.status}`);
            resultEl.textContent = `Klart: ${result.importedZones.toLocaleString("sv-SE")} tagna zoner importerades för ${result.regionName}.`;
        } catch (error) {
            resultEl.textContent = error.message;
            importBtn.disabled = false;
        }
    });
}

document.addEventListener("DOMContentLoaded", setupUntakenImport);


function canonicalUntakenToPayload(exportData) {
    if (!exportData || exportData.version !== 1) throw new Error("Okänd TurfRadar-exportversion.");
    if (exportData.type !== "untaken") throw new Error("Filen är inte en Untaken-export.");
    const regionId = Number(exportData.regionId);
    if (!Number.isInteger(regionId) || regionId <= 0) throw new Error("Filen saknar giltigt region-ID.");
    const features = exportData?.geojson?.features;
    if (exportData?.geojson?.type !== "FeatureCollection" || !Array.isArray(features)) throw new Error("Filen saknar giltig GeoJSON-data.");
    const points = features.map(feature => {
        const c = feature?.geometry?.coordinates;
        if (feature?.geometry?.type !== "Point" || !Array.isArray(c) || c.length < 2) return null;
        const longitude = Number(c[0]); const latitude = Number(c[1]);
        if (!Number.isFinite(longitude) || !Number.isFinite(latitude)) return null;
        return { name: feature?.properties?.title || feature?.properties?.name || null, longitude, latitude };
    }).filter(Boolean);
    if (!points.length) throw new Error("Exporten innehåller inga giltiga zonpunkter.");
    if (points.length > 10000) throw new Error("Exporten innehåller fler än 10 000 zoner.");
    return { turfUserId: Number(exportData.turfUserId), regionId, points };
}

function buildBookmarklet() {
    const code = `(function(){try{const c=window.MapConfig;if(!c||c.type!=="untaken"||!c.auth?.authenticated||!c.data?.sources?.untaken?.data)throw new Error("Öppna en inloggad Turfa Untaken Map först");const d={version:1,turfUserId:Number(c.auth.user_id),regionId:Number(c.data.region),type:"untaken",geojson:c.data.sources.untaken.data};const b=new Blob([JSON.stringify(d)],{type:"application/json"});const u=URL.createObjectURL(b);const a=document.createElement("a");a.href=u;a.download="turfradar-untaken-"+d.regionId+".json";document.body.appendChild(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(u),1000);}catch(e){alert("TurfRadar: "+e.message);}})();`;
    return `javascript:${code}`;
}

function setupUntakenFileImport() {
    const fileInput=document.getElementById("untaken-file"), fileMessage=document.getElementById("file-message"), dataEl=document.getElementById("untaken-data"), bookmarkletEl=document.getElementById("bookmarklet-code"), copyButton=document.getElementById("copy-bookmarklet"), turfaLink=document.getElementById("turfa-region-link");
    if(!fileInput||!dataEl||!bookmarkletEl||!copyButton||!turfaLink)return;
    bookmarkletEl.value=buildBookmarklet();
    copyButton.addEventListener("click",async()=>{try{await navigator.clipboard.writeText(bookmarkletEl.value);copyButton.textContent="Kopierad";setTimeout(()=>copyButton.textContent="Kopiera bookmarklet",1500);}catch{bookmarkletEl.select();}});
    fileInput.addEventListener("change",async()=>{
        const file=fileInput.files?.[0]; if(!file)return;
        try{
            const exportData=JSON.parse(await file.text()); const canonical=canonicalUntakenToPayload(exportData);
            const r=await fetch(`${API_BASE}/auth/me`); const me=await r.json(); if(!r.ok)throw new Error(me.detail||"Du måste vara inloggad i TurfRadar.");
            const candidates=[me.turfUserId,me.turf_user_id,me?.user?.turfUserId,me?.user?.turf_user_id].map(Number).filter(Number.isFinite);
            if(candidates.length && !candidates.includes(canonical.turfUserId)) throw new Error(`Exporten tillhör Turf-ID ${canonical.turfUserId}, men den inloggade TurfRadar-användaren har ett annat Turf-ID.`);
            dataEl.dataset.canonical=JSON.stringify({regionId:canonical.regionId,points:canonical.points});
            turfaLink.href=`https://turfa.nu/map/untaken/${canonical.regionId}`;
            turfaLink.textContent=`Öppna region ${canonical.regionId} Untaken Map på Turfa ↗`;
            fileMessage.textContent=`${file.name}: ${canonical.points.length.toLocaleString("sv-SE")} otagna zoner · Turf-ID ${canonical.turfUserId} · region ${canonical.regionId}. Klicka Analysera.`;
        }catch(error){dataEl.dataset.canonical="";fileMessage.textContent=error.message;}
    });
}

document.addEventListener("DOMContentLoaded", setupUntakenFileImport);
