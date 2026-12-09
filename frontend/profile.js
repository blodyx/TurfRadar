"use strict";

(() => {
    const API = "/turfradar/api/profile";
    const historyElement = document.getElementById("profile-history");
    const nearestElement = document.getElementById("profile-nearest");
    const profileStatus = document.getElementById("profile-status");
    const nearestStatus = document.getElementById("nearest-status");
    const profileButton = document.getElementById("refresh-profile");
    const nearestButton = document.getElementById("refresh-nearest");
    const categories = [
        ["zones", "Zoner"], ["areas", "Kommuner"], ["regions", "Regioner"],
        ["countries", "Länder"], ["players", "UT"], ["assists", "Assist"],
    ];
    const sourceNames = {
        imported: "Importerad", observed: "Observerad", manual: "Manuell",
        derived: "Härledd från zonhistorik",
    };
    const states = new Map();
    let profilePending = false;
    let nearestPending = false;
    let generation = 0;

    function append(parent, tag, text, className = "") {
        const element = document.createElement(tag);
        element.textContent = text;
        if (className) element.className = className;
        parent.appendChild(element);
        return element;
    }

    async function request(url, signal) {
        const response = await fetch(url, {
            credentials: "same-origin", cache: "no-store",
            signal: signal || AbortSignal.timeout(60000),
        });
        if (response.status === 401) {
            window.location.replace("/turfradar/?view=list");
            throw new Error("Logga in för att visa din profil.");
        }
        if (response.status === 409) {
            throw new Error("Ingen känd Turf-position. Öppna Turf och försök sedan igen.");
        }
        if (!response.ok) throw new Error(`Kunde inte hämta data (HTTP ${response.status}). Försök igen.`);
        return response.json();
    }

    function errorText(error) {
        if (error.name === "TimeoutError") return "Hämtningen tog för lång tid. Försök igen.";
        return error instanceof TypeError
            ? "Kunde inte ansluta. Kontrollera internetanslutningen och försök igen."
            : error.message;
    }

    function sourceText(source) {
        return String(source || "").split(", ").map(key => sourceNames[key] || key).join(", ");
    }

    function timestamp(value) {
        return new Date(value).toLocaleString("sv-SE");
    }

    async function loadHistory(category, state) {
        if (state.pending || state.offset === null) return;
        state.pending = true;
        state.button.disabled = true;
        state.status.textContent = "Hämtar...";
        try {
            const data = await request(`${API}/history/${category}?offset=${state.offset}`);
            if (state.generation !== generation) return;
            for (const item of data.items) {
                const li = append(state.list, "li", item.name || String(item.id));
                const notes = [sourceText(item.source)];
                if (item.first_seen) notes.push(`Första registrerade: ${timestamp(item.first_seen)}`);
                if (item.last_seen) notes.push(`Senaste registrerade: ${timestamp(item.last_seen)}`);
                append(li, "small", notes.filter(Boolean).join(" · "));
            }
            state.offset = data.nextOffset;
            state.loaded = true;
            state.status.textContent = `${state.list.children.length} poster visas.`;
            state.button.hidden = data.nextOffset === null;
            state.button.textContent = "Visa fler";
        } catch (error) {
            if (state.generation === generation) state.status.textContent = errorText(error);
        } finally {
            state.pending = false;
            state.button.disabled = false;
        }
    }

    function renderHistory(data) {
        generation += 1;
        states.clear();
        historyElement.replaceChildren();
        document.getElementById("profile-identity").textContent =
            `${data.user.name} · Turf-ID ${data.user.turfUserId}`;
        for (const [category, label] of categories) {
            const details = append(historyElement, "details", "", "card");
            append(details, "summary", `${label}: ${data.counts[category]}`);
            const status = append(details, "p", "", "status-text");
            status.setAttribute("role", "status");
            const list = append(details, "ul", "");
            const button = append(details, "button", "Hämta poster", "action-button");
            button.type = "button";
            const state = {
                status, list, button, offset: 0, pending: false, loaded: false, generation,
            };
            states.set(category, state);
            button.addEventListener("click", () => loadHistory(category, state));
            details.addEventListener("toggle", () => {
                if (details.open && !state.loaded) loadHistory(category, state);
            });
        }
    }

    async function loadProfile() {
        if (profilePending) return;
        profilePending = true;
        profileButton.disabled = true;
        profileStatus.textContent = "Hämtar historik...";
        historyElement.setAttribute("aria-busy", "true");
        try {
            renderHistory(await request(API));
            profileStatus.textContent = `Senast hämtad: ${new Date().toLocaleTimeString("sv-SE")}.`;
        } catch (error) {
            profileStatus.textContent = errorText(error);
        } finally {
            profilePending = false;
            profileButton.disabled = false;
            historyElement.setAttribute("aria-busy", "false");
        }
    }

    function distance(value) {
        if (!Number.isFinite(Number(value))) return "Avstånd saknas";
        return value < 1000 ? `${value} m`
            : `${(value / 1000).toLocaleString("sv-SE", { maximumFractionDigits: 1 })} km`;
    }

    function mapLink(parent, target, latitude, longitude) {
        if (latitude == null || longitude == null
            || !Number.isFinite(Number(latitude)) || !Number.isFinite(Number(longitude))) return;
        const link = append(parent, "a", "Visa på kartan", "action-button");
        link.href = `/turfradar/map.html?view=${target.category === "assist" ? "radar" : "explore"}`;
        link.addEventListener("click", event => {
            try {
                sessionStorage.setItem("turfradar-map-target", JSON.stringify({
                    ...target, latitude: Number(latitude), longitude: Number(longitude),
                }));
                sessionStorage.setItem("turfradar-map-mode", target.category === "assist" ? "radar" : "explore");
            } catch {
                event.preventDefault();
                nearestStatus.textContent = "Kunde inte spara kartvalet i webbläsaren.";
            }
        });
    }

    const regionNames = new Intl.DisplayNames(["sv-SE"], { type: "region" });

    function renderGeography(info, item) {
        const country = item.effectiveCountry;
        const countryName = typeof country === "string" && /^[a-z]{2}$/i.test(country)
            ? regionNames.of(country.toUpperCase()) || country : country;
        const entries = [
            ["Kommun", item.areaName, item.areaTaken],
            ["Region", item.regionName, item.regionTaken],
            ["Land", countryName, item.countryTaken],
        ].filter(([, name, taken]) => name && typeof taken === "boolean");
        if (!entries.length) return;

        const scopes = append(info, "div", "", "zone-scopes");
        for (const [label, name, taken] of entries) {
            const tag = append(scopes, "span", name, `scope-tag ${taken ? "taken" : "untaken"}`);
            const description = `${label}: ${name} – ${taken ? "tagen" : "inte registrerad som tagen"}`;
            tag.title = description;
            tag.setAttribute("role", "img");
            tag.setAttribute("aria-label", description);
        }
    }

    function renderNearest(data) {
        nearestElement.replaceChildren();
        const definitions = [
            ["uniquePlayer", "UT"], ["assist", "Assist"], ["untakenZone", "Otagen zon"],
            ["ftt", "FTT"], ["newArea", "Ny kommun"], ["newRegion", "Ny region"],
            ["newCountry", "Nytt land"],
        ];
        for (const [key, label] of definitions) {
            const item = data.nearest[key];
            const card = append(nearestElement, "article", "", "card");
            const info = append(card, "div", "", "nearest-details");
            append(info, "strong", label);
            if (!item) {
                append(info, "p", "Ingen registrerad möjlighet hittades.");
                continue;
            }
            append(info, "h3", item.name);
            if (item.zoneName) append(info, "p", `Zon: ${item.zoneName}`);
            renderGeography(info, item);
            append(card, "span", distance(item.distanceM), "distance");
            if (key === "uniquePlayer") {
                // UT is a zone-owner relationship: navigate to the zone,
                // never to an unrelated live position of its owner.
                mapLink(card, {
                    objectType: "zone", zoneId: item.zoneId, category: "unique", name: item.zoneName,
                    distanceM: item.distanceM, categories: ["unique"], properties: { unique: true },
                }, item.zoneLatitude, item.zoneLongitude);
            } else if (key === "assist") {
                mapLink(card, {
                    objectType: "player", category: "assist", turfId: item.turfId,
                    name: item.name, positionUpdatedAt: item.positionUpdatedAt,
                }, item.latitude, item.longitude);
            } else {
                const category = { untakenZone: "untaken" }[key] || key;
                mapLink(card, {
                    objectType: "zone", zoneId: item.zoneId, category, name: item.name,
                    distanceM: item.distanceM, categories: [category], properties: { [category]: true },
                }, item.latitude, item.longitude);
            }
        }
    }

    async function loadNearest() {
        if (nearestPending) return;
        nearestPending = true;
        nearestButton.disabled = true;
        nearestStatus.textContent = "Söker närmaste möjligheter...";
        nearestElement.setAttribute("aria-busy", "true");
        try {
            const data = await request(`${API}/nearest`);
            renderNearest(data);
            const position = data.user.positionUpdatedAt
                ? timestamp(data.user.positionUpdatedAt) : "okänd tidpunkt";
            nearestStatus.textContent =
                `Senast hämtad: ${new Date().toLocaleTimeString("sv-SE")}. Turf-position: ${position}.`;
        } catch (error) {
            nearestStatus.textContent = errorText(error);
            // Do not display stale opportunities as if the refresh succeeded.
            nearestElement.replaceChildren();
        } finally {
            nearestPending = false;
            nearestButton.disabled = false;
            nearestElement.setAttribute("aria-busy", "false");
        }
    }

    profileButton.addEventListener("click", loadProfile);
    nearestButton.addEventListener("click", loadNearest);
    // Independent requests: a missing position or slow Nearest does not block history.
    loadProfile();
    loadNearest();
})();
