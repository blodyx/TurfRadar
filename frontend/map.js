(function () {
    "use strict";

    const API_URL = "/turfradar/api/radar";
    const EXPLORE_API_URL = "/turfradar/api/map/explore";
    const GHOST_TRAIL_API_URL = "/turfradar/api/radar/assist-trail";
    const REFRESH_MS = 30000;
    const EXPLORE_DEBOUNCE_MS = 350;
    const MAP_TARGET_KEY = "turfradar-map-target";
    const MAP_MODE_KEY = "turfradar-map-mode";
    const LAST_VIEW_KEY = "turfradar-last-view";
    const RADAR_FILTERS_KEY = "turfradar-view-filters-radar";
    const EXPLORE_FILTERS_KEY = "turfradar-view-filters-explore";
    const RADAR_VIEW_KEY = "turfradar-radar-view";
    const EXPLORE_VIEW_KEY = "turfradar-explore-view";
    const GHOST_TRAIL_MAX_AGE_MS = 30 * 60 * 1000;
    const GHOST_POSITION_MAX_AGE_MS = 5 * 60 * 1000;
    const mapElement = document.getElementById("radar-map");
    const noticeElement = document.getElementById("map-notice");
    const modeElement = document.getElementById("map-mode");
    const ageElement = document.getElementById("map-position-age");
    const updatedElement = document.getElementById("map-updated");
    const nearestElement = document.getElementById("nearest-outside");
    const nearestListElement = document.getElementById("nearest-outside-list");
    const exploreSummaryElement = document.getElementById("explore-summary");
    const exploreSummaryTextElement = document.getElementById("explore-summary-text");
    const selectedTargetElement = document.getElementById("selected-target");
    const selectedTargetNameElement = document.getElementById("selected-target-name");
    const selectedTargetAgeElement = document.getElementById("selected-target-age");
    const mapLegendElement = document.getElementById("map-legend");
    const clearSelectedTargetButton = document.getElementById("clear-selected-target");
    const returnToRadarButton = document.getElementById("return-to-radar");
    const ghostTrailPanel = document.getElementById("ghost-trail-panel");
    const ghostTrailTitle = document.getElementById("ghost-trail-title");
    const ghostTrailStatus = document.getElementById("ghost-trail-status");
    const ghostTrailEvents = document.getElementById("ghost-trail-events");
    const ghostTrailReturnButton = document.getElementById("ghost-trail-return");
    const ghostTrailCloseButton = document.getElementById("ghost-trail-close");

    let map;
    let markerLayer;
    let areaLayer;
    let exploreLayer;
    let selectedLayer;
    let playerMarker;
    let lastPositionSignature = null;
    let initialized = false;
    let latestRadarData = null;
    let exploreRequestController = null;
    let exploreDebounceTimer = null;
    let latestExploreData = null;
    let apiNotice = null;
    let tileNotice = null;
    let currentMode = loadStoredMode();
    let selectedTarget = loadSelectedTarget();
    let manualNavigationUntil = 0;
    let selectedGhostPlayerId = null;
    let selectedGhostPlayerName = null;
    let ghostTrailLayerGroup;
    let ghostTrailRequestController = null;
    let programmaticMoveUntil = 0;
    let manualMoveDetected = false;
    let mapSettingsRequestPending = false;
    let radarViewportSignatureValue = null;

    function showNotice(message, kind) {
        apiNotice = { message, kind: kind || "info" };
        renderNotice();
    }

    function hideNotice() {
        apiNotice = null;
        renderNotice();
    }

    function renderNotice() {
        const notice = apiNotice || tileNotice;
        if (!notice) {
            noticeElement.hidden = true;
            return;
        }
        noticeElement.textContent = notice.message;
        noticeElement.className = `notice ${notice.kind}`;
        noticeElement.hidden = false;
    }

    function setTileNotice(message) {
        tileNotice = message ? { message, kind: "error" } : null;
        renderNotice();
    }

    function loadStoredMode() {
        try {
            const requestedView = new URL(location.href).searchParams.get("view");
            if (requestedView === "explore") {
                const serialized = sessionStorage.getItem(MAP_TARGET_KEY);
                if (serialized) {
                    const target = JSON.parse(serialized);
                    if (
                        target
                        && ["player", "zone"].includes(target.objectType)
                        && target.category !== "assist"
                        && validCoordinate(target)
                    ) {
                        return "explore";
                    }
                }
            }
            return "radar";
        } catch (error) {
            console.error(error);
            showNotice("Kartläget kunde inte läsas från webbläsaren.", "error");
            return "radar";
        }
    }

    function httpErrorMessage(status) {
        if (status >= 500) return `Radarservern svarade med HTTP ${status}. Försök igen senare.`;
        return `Radar-API svarade med HTTP ${status}. Kontrollera inloggningen och försök igen.`;
    }

    function formatDistance(distanceM) {
        if (distanceM === null || distanceM === undefined) return "";
        if (distanceM >= 1000) {
            return `${(distanceM / 1000).toFixed(1).replace(".", ",")} km`;
        }
        return `${Math.round(distanceM).toLocaleString("sv-SE")} m`;
    }

    function formatAge(seconds) {
        if (seconds === null || seconds === undefined) return "";
        if (seconds < 60) return "just nu";
        if (seconds < 3600) return `${Math.floor(seconds / 60)} min sedan`;
        return `${Math.floor(seconds / 3600)} h sedan`;
    }

    function loadSelectedTarget() {
        let serialized;
        try {
            serialized = sessionStorage.getItem(MAP_TARGET_KEY);
        } catch (error) {
            console.error(error);
            showNotice("Den sparade kartträffen kunde inte läsas från webbläsaren.", "error");
            return null;
        }
        if (!serialized) return null;

        try {
            const target = JSON.parse(serialized);
            if (
                !target
                || !["player", "zone"].includes(target.objectType)
                || !validCoordinate(target)
            ) {
                throw new Error("Invalid saved map target");
            }
            return target;
        } catch (error) {
            console.error(error);
            showNotice("Den sparade kartträffen är ogiltig och visas inte.", "error");
            return null;
        }
    }

    function selectedPositionAge(target) {
        if (target.objectType !== "player" || !target.positionUpdatedAt) return "";
        const timestamp = new Date(target.positionUpdatedAt).getTime();
        if (!Number.isFinite(timestamp)) return "Positionens ålder är okänd";
        const ageSeconds = Math.max(0, Math.floor((Date.now() - timestamp) / 1000));
        if (ageSeconds > 90) return `Position äldre än 90 sek · ${formatAge(ageSeconds)}`;
        return `Position ${formatAge(ageSeconds)}`;
    }

    function validCoordinate(item) {
        return item
            && item.latitude !== null
            && item.latitude !== undefined
            && item.longitude !== null
            && item.longitude !== undefined
            && Number.isFinite(Number(item.latitude))
            && Number.isFinite(Number(item.longitude))
            && Math.abs(Number(item.latitude)) <= 90
            && Math.abs(Number(item.longitude)) <= 180;
    }

    function observationTime(value, maximumAgeMs) {
        const timestamp = new Date(value).getTime();
        const age = Date.now() - timestamp;
        if (!Number.isFinite(timestamp) || age < 0 || age > maximumAgeMs) return null;
        return timestamp;
    }

    function formatObservationAge(timestamp) {
        const seconds = Math.max(0, Math.floor((Date.now() - timestamp) / 1000));
        if (seconds < 10) return "just nu";
        if (seconds < 60) return `${seconds} sek sedan`;
        const minutes = Math.floor(seconds / 60);
        return `${minutes} min sedan`;
    }

    function formatObservationClock(timestamp) {
        return new Intl.DateTimeFormat("sv-SE", {
            hour: "2-digit",
            minute: "2-digit",
        }).format(timestamp);
    }

    function showGhostTrailMessage(message) {
        ghostTrailPanel.hidden = false;
        ghostTrailStatus.textContent = message;
        ghostTrailEvents.replaceChildren();
    }

    function renderGhostTrail(data) {
        ghostTrailLayerGroup.clearLayers();
        const takeovers = (data.takeovers || [])
            .map(take => ({
                take,
                timestamp: take
                    ? observationTime(take.takenAt, GHOST_TRAIL_MAX_AGE_MS)
                    : null,
            }))
            .filter(item => item.take && item.timestamp !== null && validCoordinate(item.take))
            .map(({ take, timestamp }) => ({
                kind: "takeover",
                zoneId: take.zoneId,
                name: take.zoneName || "Zon",
                latitude: Number(take.latitude),
                longitude: Number(take.longitude),
                timestamp,
            }))
            .sort((a, b) => a.timestamp - b.timestamp)
            .slice(-2);

        const position = data.position && validCoordinate(data.position)
            ? {
                kind: "position",
                name: "Senaste position",
                latitude: Number(data.position.latitude),
                longitude: Number(data.position.longitude),
                timestamp: observationTime(data.position.updatedAt, GHOST_POSITION_MAX_AGE_MS),
            }
            : null;

        const points = takeovers.map((take, index) => ({
            ...take,
            label: takeovers.length === 2 ? `Zon ${String.fromCharCode(65 + index)}` : "Senaste zon",
        }));
        const latestTake = points[points.length - 1];
        if (
            position
            && position.timestamp !== null
            && (!latestTake || position.timestamp >= latestTake.timestamp)
        ) {
            points.push({ ...position, label: "Senaste position" });
        }

        ghostTrailEvents.replaceChildren();
        if (!points.length) {
            ghostTrailStatus.textContent = "Inget aktuellt spår tillgängligt.";
            return;
        }

        ghostTrailStatus.textContent = `${points.length} observation${points.length === 1 ? "" : "er"}`;
        if (points.length > 1) {
            L.polyline(
                points.map(point => [point.latitude, point.longitude]),
                {
                    color: "#69e5dc",
                    weight: 2,
                    opacity: 0.62,
                    dashArray: "5 8",
                    interactive: false,
                    className: "ghost-trail-line",
                }
            ).addTo(ghostTrailLayerGroup);
        }

        points.forEach((point, index) => {
            if (point.kind === "position") {
                const marker = L.marker([point.latitude, point.longitude], {
                    icon: L.divIcon({
                        className: "ghost-position-icon",
                        html: '<span class="ghost-position-dot"></span>',
                        iconSize: [24, 24],
                        iconAnchor: [12, 12],
                    }),
                    title: `${point.label}: ${data.player?.name || "Assistkandidat"}`,
                    zIndexOffset: 1400,
                });
                marker.addTo(ghostTrailLayerGroup);
            } else {
                L.circleMarker([point.latitude, point.longitude], {
                    radius: index === points.length - 1 ? 7 : 5,
                    color: "#73e8d4",
                    weight: 2,
                    opacity: index === points.length - 1 ? 0.9 : 0.5,
                    fillColor: "#73e8d4",
                    fillOpacity: index === points.length - 1 ? 0.58 : 0.25,
                    interactive: false,
                }).addTo(ghostTrailLayerGroup);
            }

            const item = document.createElement("li");
            item.className = `ghost-trail-event ${point.kind === "position" ? "current" : ""}`;
            const label = document.createElement("strong");
            label.textContent = `${point.label}${point.kind === "takeover" ? ` · ${point.name}` : ""}`;
            const time = document.createElement("span");
            time.textContent = `${formatObservationClock(point.timestamp)} · ${formatObservationAge(point.timestamp)}`;
            item.append(label, time);
            ghostTrailEvents.appendChild(item);
        });
    }

    async function loadGhostTrail(turfId, name, refresh = false) {
        if (currentMode !== "radar" || !/^\d+$/.test(String(turfId))) return;
        const playerId = String(turfId);
        const newSelection = selectedGhostPlayerId !== playerId;
        selectedGhostPlayerId = playerId;
        selectedGhostPlayerName = name || (newSelection ? "Assistkandidat" : selectedGhostPlayerName);
        manualNavigationUntil = Infinity;
        if (ghostTrailRequestController) ghostTrailRequestController.abort();
        if (!refresh) {
            ghostTrailLayerGroup.clearLayers();
            ghostTrailPanel.hidden = false;
            ghostTrailTitle.textContent = `Ghost Trail: ${selectedGhostPlayerName}`;
            ghostTrailStatus.textContent = "Hämtar aktuella observationer...";
            ghostTrailEvents.replaceChildren();
        }

        const controller = new AbortController();
        ghostTrailRequestController = controller;
        try {
            const response = await fetch(
                `${GHOST_TRAIL_API_URL}/${encodeURIComponent(playerId)}`,
                {
                    credentials: "same-origin",
                    cache: "no-store",
                    signal: controller.signal,
                }
            );
            if (response.status === 401) {
                showNotice("Logga in på TurfRadar för att visa assistspår.", "info");
                window.location.replace("/turfradar/");
                return;
            }
            if (response.status === 404) {
                ghostTrailLayerGroup.clearLayers();
                showGhostTrailMessage("Inget aktuellt spår tillgängligt.");
                return;
            }
            const data = await response.json();
            if (!response.ok) {
                throw new Error(data?.detail || `Spår-API svarade med HTTP ${response.status}.`);
            }
            if (controller.signal.aborted || selectedGhostPlayerId !== playerId) return;
            selectedGhostPlayerName = data.player?.name || selectedGhostPlayerName;
            ghostTrailTitle.textContent = `Ghost Trail: ${selectedGhostPlayerName}`;
            renderGhostTrail(data);
        } catch (error) {
            if (error.name === "AbortError") return;
            console.error(error);
            ghostTrailLayerGroup.clearLayers();
            showGhostTrailMessage(error instanceof Error ? error.message : "Spåret kunde inte hämtas.");
        } finally {
            if (ghostTrailRequestController === controller) {
                ghostTrailRequestController = null;
            }
        }
    }

    function clearGhostTrail() {
        if (ghostTrailRequestController) ghostTrailRequestController.abort();
        ghostTrailRequestController = null;
        selectedGhostPlayerId = null;
        selectedGhostPlayerName = null;
        manualNavigationUntil = 0;
        ghostTrailLayerGroup.clearLayers();
        ghostTrailPanel.hidden = true;
        if (selectedTarget?.category === "assist") {
            selectedTarget = null;
            try {
                sessionStorage.removeItem(MAP_TARGET_KEY);
            } catch (error) {
                console.error(error);
                showNotice("Den valda assistspelaren kunde inte rensas från webbläsaren.", "error");
            }
        }
    }

    function returnToRadar() {
        clearGhostTrail();
        setMapMode("radar");
        manualNavigationUntil = 0;
        if (!fitRadarToSearchArea(latestRadarData, true)) {
            showNotice("Din senaste position är inte tillgänglig ännu.", "info");
        }
    }

    function runProgrammaticMove(move, durationMs = 2500) {
        programmaticMoveUntil = Math.max(programmaticMoveUntil, Date.now() + durationMs);
        move();
    }

    function centerOnPlayer(user = latestRadarData?.user, animate = false) {
        if (!validCoordinate(user)) return false;
        runProgrammaticMove(() => {
            map.setView(
                [Number(user.latitude), Number(user.longitude)],
                Math.max(map.getZoom(), 14),
                { animate }
            );
        });
        return true;
    }

    const RADAR_DEFAULT_FILTERS = {
        unique: true,
        assist: true,
        untaken: true,
        ftt: true,
        newArea: true,
        newRegion: true,
        newCountry: true,
    };
    const EXPLORE_DEFAULT_FILTERS = {
        untaken: true,
        ftt: true,
        newArea: true,
        newRegion: true,
        newCountry: true,
        unique: true,
        assist: true,
    };

    function loadViewFilters(mode) {
        const key = mode === "explore" ? EXPLORE_FILTERS_KEY : RADAR_FILTERS_KEY;
        const defaults = mode === "explore" ? EXPLORE_DEFAULT_FILTERS : RADAR_DEFAULT_FILTERS;
        try {
            const saved = JSON.parse(localStorage.getItem(key));
            if (saved && typeof saved === "object") return { ...defaults, ...saved };
        } catch (error) {
            console.error(error);
        }
        return { ...defaults };
    }

    function saveViewFilters(mode, filters) {
        localStorage.setItem(
            mode === "explore" ? EXPLORE_FILTERS_KEY : RADAR_FILTERS_KEY,
            JSON.stringify(filters)
        );
    }

    function renderMapFilterControls() {
        const options = document.getElementById("map-filter-options");
        const heading = document.getElementById("map-filter-heading");
        const filters = loadViewFilters(currentMode);
        const entries = currentMode === "explore"
            ? [
                ["unique", "UT"],
                ["assist", "Assist"],
                ["untaken", "Otagna zoner"],
                ["ftt", "FTT"],
                ["newArea", "Ny kommun"],
                ["newRegion", "Ny region"],
                ["newCountry", "Nytt land"],
            ]
            : [
                ["unique", "UT"],
                ["assist", "Assist"],
                ["untaken", "Otagna zoner"],
                ["ftt", "FTT"],
                ["newArea", "Ny kommun"],
                ["newRegion", "Ny region"],
                ["newCountry", "Nytt land"],
            ];
        heading.textContent = currentMode === "explore" ? "Visa i Utforska" : "Visa i Radar";
        options.replaceChildren();
        entries.forEach(([key, label]) => {
            const labelElement = document.createElement("label");
            const input = document.createElement("input");
            input.type = "checkbox";
            input.checked = Boolean(filters[key]);
            input.addEventListener("change", () => {
                const next = loadViewFilters(currentMode);
                next[key] = input.checked;
                saveViewFilters(currentMode, next);
                renderMapFilterControls();
                if (currentMode === "explore") {
                    if (latestExploreData) renderExploreData(latestExploreData);
                } else if (latestRadarData) {
                    renderMarkers(latestRadarData);
                }
            });
            const text = document.createElement("span");
            text.textContent = label;
            labelElement.append(input, text);
            options.appendChild(labelElement);
        });
        document.getElementById("map-filter-count").textContent =
            String(entries.filter(([key]) => filters[key]).length);
    }

    function pointInPolygon(latitude, longitude, polygon) {
        if (!polygon || polygon.type !== "Polygon") return false;
        const ring = polygon.coordinates && polygon.coordinates[0];
        if (!ring || ring.length < 3) return false;
        let inside = false;
        for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
            const xi = ring[i][0], yi = ring[i][1];
            const xj = ring[j][0], yj = ring[j][1];
            const intersects =
                ((yi > latitude) !== (yj > latitude))
                && (longitude < (xj - xi) * (latitude - yi) / ((yj - yi) || 1e-12) + xi);
            if (intersects) inside = !inside;
        }
        return inside;
    }

    function inSearchArea(item, data) {
        if (!validCoordinate(item)) return false;
        const user = data.user;
        if (data.searchArea) {
            return pointInPolygon(Number(item.latitude), Number(item.longitude), data.searchArea);
        }
        if (user.latitude === null || user.latitude === undefined
            || user.longitude === null || user.longitude === undefined) return false;
        const earthRadius = 6371000;
        const lat1 = Number(user.latitude) * Math.PI / 180;
        const lat2 = Number(item.latitude) * Math.PI / 180;
        const deltaLat = (Number(item.latitude) - Number(user.latitude)) * Math.PI / 180;
        const deltaLon = (Number(item.longitude) - Number(user.longitude)) * Math.PI / 180;
        const haversine =
            Math.sin(deltaLat / 2) ** 2
            + Math.cos(lat1) * Math.cos(lat2) * Math.sin(deltaLon / 2) ** 2;
        return earthRadius * 2 * Math.atan2(Math.sqrt(haversine), Math.sqrt(1 - haversine))
            <= Number(user.radiusM);
    }

    function escapeHtml(value) {
        const node = document.createElement("span");
        node.textContent = value == null ? "" : String(value);
        return node.innerHTML;
    }

    function markerIcon(category) {
        const symbols = {
            ut: "U",
            assist: "A",
            untaken: "Z",
            ftt: "F",
            area: "K",
            region: "R",
            country: "L",
        };
        return L.divIcon({
            className: "radar-marker-icon",
            html: `<div class="radar-marker ${category}"><span>${symbols[category] || "?"}</span></div>`,
            iconSize: [30, 30],
            iconAnchor: [15, 28],
            popupAnchor: [0, -26],
        });
    }

    function zoneFromName(zone) {
        if (!zone) return "";
        return zone.name || zone.zoneName || "";
    }

    function mergedZoneMarkers(data) {
        const zones = new Map();
        function addZone(zone, category) {
            if (!zone || !validCoordinate(zone) || !inSearchArea(zone, data)) return;
            const id = String(zone.id || zone.zoneId);
            if (!zones.has(id)) {
                zones.set(id, {
                    id,
                    name: zoneFromName(zone),
                    latitude: Number(zone.latitude),
                    longitude: Number(zone.longitude),
                    distanceM: zone.distanceM ?? zone.distance_m,
                    badges: new Set(),
                    isFttCandidate: Boolean(zone.is_ftt_candidate || zone.isFttCandidate),
                });
            }
            const marker = zones.get(id);
            marker.badges.add(category);
            if (zone.is_ftt_candidate || zone.isFttCandidate) {
                marker.isFttCandidate = true;
                marker.badges.add("FTT");
            }
            if (zone.areaName && !zone.areaTaken) marker.badges.add("Ny kommun");
            if (zone.regionName && !zone.regionTaken) marker.badges.add("Ny region");
            if (zone.effectiveCountry && !zone.countryTaken) marker.badges.add("Nytt land");
        }

        (data.zones || []).forEach(zone => addZone({ ...zone, id: zone.id }, "UT"));
        (data.untakenZones || []).forEach(zone => addZone({
            ...zone,
            id: zone.id,
        }, "Otagen zon"));

        if (data.nearest) {
            const categories = [
                ["untakenZone", "Otagen zon"],
                ["ftt", "FTT"],
                ["newArea", "Ny kommun"],
                ["newRegion", "Ny region"],
                ["newCountry", "Nytt land"],
            ];
            categories.forEach(([key, badge]) => {
                const zone = data.nearest[key];
                if (zone) addZone({
                    ...zone,
                    id: zone.zoneId,
                    name: zone.name,
                }, badge);
            });
        }
        return Array.from(zones.values());
    }

    function activeRadarCategory(marker, filters) {
        if (marker.badges.has("FTT") && filters.ftt) return "ftt";
        if (marker.badges.has("UT") && filters.unique) return "ut";
        if (marker.badges.has("Nytt land") && filters.newCountry) return "country";
        if (marker.badges.has("Ny region") && filters.newRegion) return "region";
        if (marker.badges.has("Ny kommun") && filters.newArea) return "area";
        if (marker.badges.has("Otagen zon") && filters.untaken) return "untaken";
        return null;
    }

    function activeExploreCategory(properties, filters) {
        if (properties.ftt && filters.ftt) return "ftt";
        if (properties.unique && filters.unique) return "ut";
        if (properties.newCountry && filters.newCountry) return "country";
        if (properties.newRegion && filters.newRegion) return "region";
        if (properties.newArea && filters.newArea) return "area";
        if (properties.untaken && filters.untaken) return "untaken";
        return null;
    }

    function popupContent(marker) {
        const badges = Array.from(marker.badges)
            .map(badge => `<span class="map-badge">${escapeHtml(badge)}</span>`)
            .join("");
        const distance = marker.distanceM !== undefined
            ? `<p><strong>${formatDistance(marker.distanceM)}</strong></p>`
            : "";
        const geography = [marker.areaName, marker.regionName, marker.effectiveCountry]
            .filter(Boolean)
            .map(escapeHtml)
            .join(" · ");
        return `<div class="map-popup">
            <h3>${escapeHtml(marker.name || "Okänd zon")}</h3>
            ${distance}
            ${geography ? `<p>${geography}</p>` : ""}
            <div class="map-popup-badges">${badges}</div>
            <a href="/turfradar/?highlightZone=${encodeURIComponent(marker.id)}">Visa i listan</a>
        </div>`;
    }

    function renderMarkers(data) {
        markerLayer.clearLayers();
        const markers = mergedZoneMarkers(data);
        const filters = loadViewFilters("radar");

        markers.forEach(marker => {
            const category = activeRadarCategory(marker, filters);
            if (!category) return;
            L.marker([marker.latitude, marker.longitude], {
                icon: markerIcon(category),
                title: marker.name,
            }).bindPopup(popupContent(marker), {
                closeButton: true,
                maxWidth: 260,
            }).addTo(markerLayer);
        });

        (data.assistCandidates || []).forEach(player => {
            if (!filters.assist) return;
            if (!validCoordinate(player) || !inSearchArea(player, data)) return;
            L.marker([Number(player.latitude), Number(player.longitude)], {
                icon: markerIcon("assist"),
                title: player.name,
            }).bindPopup(`<div class="map-popup">
                <h3>${escapeHtml(player.name)}</h3>
                <p><strong>${formatDistance(player.distanceM)}</strong></p>
                <div class="map-popup-badges"><span class="map-badge">Assistmöjlighet</span></div>
                <button type="button" class="ghost-trail-trigger" data-ghost-trail-player="${escapeHtml(player.turfId)}" data-ghost-trail-name="${escapeHtml(player.name)}" data-ghost-trail-latitude="${Number(player.latitude)}" data-ghost-trail-longitude="${Number(player.longitude)}">Visa spår</button>
            </div>`, { closeButton: true, maxWidth: 260 }).addTo(markerLayer);
        });

    }

    function renderSearchArea(data, shouldFit = false) {
        areaLayer.clearLayers();
        const user = data.user;
        const latitude = Number(user.latitude);
        const longitude = Number(user.longitude);
        if (!Number.isFinite(latitude) || !Number.isFinite(longitude)) return;

        let bounds;
        const areaColor = currentMode === "radar" ? "#58efaa" : "#62d7ff";
        if (data.searchArea) {
            const polygon = L.geoJSON(data.searchArea, {
                style: {
                    color: areaColor,
                    weight: 2,
                    opacity: 0.9,
                    fillColor: areaColor,
                    fillOpacity: 0.07,
                },
            }).addTo(areaLayer);
            bounds = polygon.getBounds();
        } else {
            const radius = Number(user.radiusM);
            L.circle([latitude, longitude], {
                radius,
                color: areaColor,
                weight: 2,
                opacity: 0.9,
                fillColor: areaColor,
                fillOpacity: 0.06,
            }).addTo(areaLayer);
            const latitudeDelta = radius / 6371008.8 * 180 / Math.PI;
            const longitudeDelta = latitudeDelta
                / Math.max(Math.abs(Math.cos(latitude * Math.PI / 180)), 0.01);
            bounds = L.latLngBounds(
                [
                    Math.max(-90, latitude - latitudeDelta),
                    Math.max(-180, longitude - longitudeDelta),
                ],
                [
                    Math.min(90, latitude + latitudeDelta),
                    Math.min(180, longitude + longitudeDelta),
                ]
            );
        }
        if (shouldFit) fitSearchArea(bounds);
    }

    function fitSearchArea(bounds) {
        if (bounds.isValid()) {
            runProgrammaticMove(() => {
                map.fitBounds(bounds.pad(0.08), {
                    animate: initialized,
                });
            });
        }
    }

    function radarViewportSignature(data) {
        if (!data?.user) return null;
        const user = data.user;
        return JSON.stringify({
            latitude: Number(user.latitude),
            longitude: Number(user.longitude),
            radiusM: Number(user.radiusM),
            radarMode: user.radarMode,
            searchArea: data.searchArea || null,
        });
    }

    function fitRadarToSearchArea(data, animate = false) {
        if (!data?.user) return false;
        const user = data.user;
        const latitude = Number(user.latitude);
        const longitude = Number(user.longitude);
        if (!validCoordinate({ latitude, longitude })) return false;

        let bounds;
        if (data.searchArea) {
            const polygon = L.geoJSON(data.searchArea);
            bounds = polygon.getBounds();
        } else {
            const radius = Number(user.radiusM);
            if (!Number.isFinite(radius) || radius <= 0) return false;
            const latitudeDelta = radius / 6371008.8 * 180 / Math.PI;
            const longitudeDelta = latitudeDelta
                / Math.max(Math.abs(Math.cos(latitude * Math.PI / 180)), 0.01);
            bounds = L.latLngBounds(
                [
                    Math.max(-90, latitude - latitudeDelta),
                    Math.max(-180, longitude - longitudeDelta),
                ],
                [
                    Math.min(90, latitude + latitudeDelta),
                    Math.min(180, longitude + longitudeDelta),
                ]
            );
        }
        if (!bounds?.isValid()) return false;
        runProgrammaticMove(() => {
            map.fitBounds(bounds.pad(0.12), { animate });
        });
        return true;
    }

    function renderPlayer(data) {
        const user = data.user;
        const point = [Number(user.latitude), Number(user.longitude)];
        if (!Number.isFinite(point[0]) || !Number.isFinite(point[1])) return;

        if (playerMarker) {
            playerMarker.setLatLng(point);
        } else {
            playerMarker = L.marker(point, {
                icon: L.divIcon({
                    className: "radar-player-icon",
                    html: '<div class="radar-player"></div>',
                    iconSize: [20, 20],
                    iconAnchor: [10, 10],
                }),
                title: "Din senaste kända Turf-position",
                zIndexOffset: 1000,
            }).addTo(map);
        }
    }

    function pulseSearchArea(data) {
        if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
        const user = data.user;
        const point = [Number(user.latitude), Number(user.longitude)];
        if (!Number.isFinite(point[0]) || !Number.isFinite(point[1])) return;

        const pulseCircle = L.circle(point, {
            radius: data.searchArea ? 100 : 30,
            color: "#62d7ff",
            weight: 2,
            fillOpacity: 0.03,
            interactive: false,
            className: "radar-pulse",
        }).addTo(map);

        const targetRadius = data.searchArea ? 20000 : Number(user.radiusM);
        const started = performance.now();
        const duration = 1400;
        function step(now) {
            if (!document.hidden) {
                const progress = Math.min(1, (now - started) / duration);
                pulseCircle.setRadius(30 + (targetRadius - 30) * progress);
                pulseCircle.setStyle({ opacity: 0.9 * (1 - progress), fillOpacity: 0.08 * (1 - progress) });
            }
            if (now - started < duration) {
                requestAnimationFrame(step);
            } else {
                map.removeLayer(pulseCircle);
            }
        }
        requestAnimationFrame(step);
    }

    function renderNearestOutside(data) {
        const nearest = data.nearest;
        const filters = loadViewFilters("radar");
        if (!nearest || !data.user.radarNearest) {
            nearestElement.hidden = true;
            nearestListElement.replaceChildren();
            return;
        }

        const entries = [];
        const categories = [
            ["untakenZone", "Otagen zon", "untaken"],
            ["ftt", "FTT", "ftt"],
            ["newArea", "Ny kommun", "newArea"],
            ["newRegion", "Ny region", "newRegion"],
            ["newCountry", "Nytt land", "newCountry"],
        ];
        categories.forEach(([key, label, filterKey]) => {
            const zone = nearest[key];
            if (filters[filterKey] && zone && !inSearchArea(zone, data)) {
                entries.push({ label, name: zone.name, distanceM: zone.distanceM });
            }
        });
        if (filters.assist && nearest.assist && !inSearchArea(nearest.assist, data)) {
            entries.push({ label: "Assist", name: nearest.assist.name, distanceM: nearest.assist.distanceM });
        }
        nearestListElement.replaceChildren();
        entries.forEach(entry => {
            const row = document.createElement("div");
            row.className = "nearest-outside-list-item";
            const label = document.createElement("strong");
            label.textContent = `${entry.label}: ${entry.name || ""}`;
            const distance = document.createElement("span");
            distance.textContent = formatDistance(entry.distanceM);
            row.append(label, distance);
            nearestListElement.appendChild(row);
        });
        nearestElement.hidden = entries.length === 0;
    }

    function initialMapView() {
        if (selectedTarget && !(selectedTarget.category === "assist" && currentMode !== "radar")) {
            return {
                center: [Number(selectedTarget.latitude), Number(selectedTarget.longitude)],
                zoom: 15,
            };
        }
        try {
            const stateKey = currentMode === "explore" ? EXPLORE_VIEW_KEY : RADAR_VIEW_KEY;
            const saved = JSON.parse(sessionStorage.getItem(stateKey) || "null");
            if (
                saved
                && Array.isArray(saved.center)
                && saved.center.length === 2
                && saved.center.every(Number.isFinite)
                && Math.abs(saved.center[0]) <= 90
                && Math.abs(saved.center[1]) <= 540
                && Number.isFinite(saved.zoom)
            ) {
                return { center: saved.center, zoom: Math.min(19, Math.max(2, saved.zoom)) };
            }
        } catch (error) {
            console.error(error);
            showNotice("Den sparade kartvyn kunde inte läsas.", "error");
        }
        return { center: [59.33, 18.06], zoom: 10 };
    }

    function ensureMap() {
        if (map) return;
        const view = initialMapView();
        map = L.map(mapElement, {
            zoomControl: true,
            attributionControl: true,
            dragging: true,
            scrollWheelZoom: false,
            doubleClickZoom: false,
            tapHold: true,
        });
        runProgrammaticMove(() => {
            map.setView(view.center, view.zoom, { animate: false });
        });
        const tiles = L.tileLayer(
            "https://tile.openstreetmap.de/{z}/{x}/{y}.png",
            {
                attribution: "&copy; OpenStreetMap-bidragsgivare",
                maxZoom: 19,
            }
        ).addTo(map);
        tiles.on("tileerror", () => {
            setTileNotice("Kartbakgrunden kunde inte hämtas från karttjänsten. Kontrollera nätverksåtkomst.");
        });
        tiles.on("tileload", () => {
            setTileNotice(null);
        });
        markerLayer = L.layerGroup().addTo(map);
        areaLayer = L.featureGroup().addTo(map);
        exploreLayer = L.layerGroup().addTo(map);
        selectedLayer = L.layerGroup().addTo(map);
        ghostTrailLayerGroup = L.layerGroup().addTo(map);
        map.on("dragstart", () => {
            if (Date.now() >= programmaticMoveUntil) {
                manualMoveDetected = true;
            }
            if (currentMode === "radar" && Date.now() >= programmaticMoveUntil) {
                manualNavigationUntil = Date.now() + 12000;
            }
        });
        map.on("zoomstart", () => {
            if (Date.now() >= programmaticMoveUntil) {
                manualMoveDetected = true;
            }
        });
        map.on("moveend", () => {
            const wasProgrammaticMove = Date.now() < programmaticMoveUntil;
            try {
                const center = map.getCenter();
                const stateKey = currentMode === "explore" ? EXPLORE_VIEW_KEY : RADAR_VIEW_KEY;
                sessionStorage.setItem(stateKey, JSON.stringify({
                    center: [center.lat, center.lng],
                    zoom: map.getZoom(),
                }));
            } catch (error) {
                console.error(error);
            }
            if (!wasProgrammaticMove && manualMoveDetected && currentMode === "radar") {
                manualMoveDetected = false;
                setMapMode("explore");
                return;
            }
            manualMoveDetected = false;
            if (currentMode === "explore") scheduleExploreSearch();
        });
    }

    function renderSelectedTarget() {
        selectedLayer.clearLayers();
        selectedTargetElement.hidden =
            currentMode !== "explore"
            || !selectedTarget
            || selectedTarget.category === "assist";
        if (!selectedTarget) return;
        if (selectedTarget.category === "assist") return;

        selectedTargetNameElement.textContent = selectedTarget.name || "Vald träff";
        selectedTargetAgeElement.textContent = selectedPositionAge(selectedTarget);
        const icon = L.divIcon({
            className: "",
            html: '<div class="explore-marker selected"><span>★</span></div>',
            iconSize: [36, 36],
            iconAnchor: [18, 30],
        });
        const positionAge = selectedPositionAge(selectedTarget);
        const popup = `<div class="map-popup">
            <h3>${escapeHtml(selectedTarget.name || "Vald träff")}</h3>
            ${positionAge ? `<p>${escapeHtml(positionAge)}</p>` : ""}
            <div class="map-popup-badges"><span class="map-badge">Vald träff</span></div>
        </div>`;
        const marker = L.marker([Number(selectedTarget.latitude), Number(selectedTarget.longitude)], {
            icon,
            title: selectedTarget.name || "Vald träff",
            zIndexOffset: 1200,
        }).bindPopup(popup, { closeButton: true, maxWidth: 260 }).addTo(selectedLayer);
        marker.openPopup();
    }

    function renderExploreData(data) {
        exploreLayer.clearLayers();
        const filters = loadViewFilters("explore");
        for (const zone of data.zones || []) {
            if (!validCoordinate(zone)) continue;
            const properties = zone.properties || {};
            const category = activeExploreCategory(properties, filters);
            if (!category) continue;
            const badges = new Set();
            if (properties.unique) badges.add("UT");
            if (properties.untaken) badges.add("Otagen zon");
            if (properties.ftt) badges.add("FTT");
            if (properties.newArea) badges.add("Ny kommun");
            if (properties.newRegion) badges.add("Ny region");
            if (properties.newCountry) badges.add("Nytt land");
            const marker = {
                id: zone.zoneId,
                name: zone.name,
                latitude: Number(zone.latitude),
                longitude: Number(zone.longitude),
                distanceM: zone.distanceM,
                areaName: zone.areaName,
                regionName: zone.regionName,
                effectiveCountry: zone.effectiveCountry,
                badges,
                isFttCandidate: Boolean(properties.ftt),
            };
            L.marker([marker.latitude, marker.longitude], {
                icon: markerIcon(category),
                title: marker.name,
            }).bindPopup(popupContent(marker), {
                closeButton: true,
                maxWidth: 260,
            }).addTo(exploreLayer);
        }

        for (const player of data.players || []) {
            if (!validCoordinate(player)) continue;
            const properties = player.properties || {};
            const showAssist = Boolean(properties.assist && filters.assist);
            if (!showAssist) continue;
            const ageSeconds = player.lastSeenAt
                ? Math.max(0, Math.floor((Date.now() - new Date(player.lastSeenAt).getTime()) / 1000))
                : null;
            const age = Number.isFinite(ageSeconds) ? formatAge(ageSeconds) : "okänd";
            const popup = `<div class="map-popup">
                <h3>${escapeHtml(player.name || "Okänd turfare")}</h3>
                <p><strong>${formatDistance(player.distanceM)}</strong></p>
                <p>Position ${escapeHtml(age)}</p>
                <div class="map-popup-badges"><span class="map-badge">Assistmöjlighet</span></div>
            </div>`;
            L.marker([Number(player.latitude), Number(player.longitude)], {
                icon: markerIcon("assist"),
                title: player.name,
            }).bindPopup(popup, { closeButton: true, maxWidth: 260 }).addTo(exploreLayer);
        }

        renderSelectedTarget();
        const summary = data.summary || {};
        const categories = [
            ["UT", summary.uniqueZones],
            ["Assist", summary.assists],
            ["Otagna", summary.untaken],
            ["FTT", summary.ftt],
            ["Ny kommun", summary.newAreas],
            ["Ny region", summary.newRegions],
            ["Nytt land", summary.newCountries],
        ];
        const totals = categories
            .filter(([, value]) => Number(value?.count || 0) > 0)
            .map(([label, value]) => `${label}: ${value.count}`)
            .join(" · ");
        const labels = {
            unique: "UT",
            untaken: "otagna zoner",
            ftt: "FTT-zoner",
            newArea: "nya kommuner",
            newRegion: "nya regioner",
            newCountry: "nya länder",
            assist: "assistmöjligheter",
        };
        const truncation = (data.truncatedCategories || []).map(key => labels[key] || key);
        if (totals) {
            exploreSummaryTextElement.textContent = `${totals}. ${data.zones?.length || 0} zoner och ${data.players?.length || 0} turfare visas.`
                + (truncation.length ? ` Fler träffar finns i området. Zooma in för att se dem.` : "");
        } else {
            exploreSummaryTextElement.textContent = truncation.length
                ? "Fler träffar finns i området. Zooma in för att se dem."
                : "Inga valda möjligheter hittades i kartområdet.";
        }
        exploreSummaryElement.hidden = false;
    }

    function longitudeForApi(longitude) {
        return ((longitude + 180) % 360 + 360) % 360 - 180;
    }

    async function requestExplore() {
        if (currentMode !== "explore" || !map) return;
        if (exploreRequestController) exploreRequestController.abort();

        const bounds = map.getBounds();
        const query = new URLSearchParams({
            south: String(bounds.getSouth()),
            west: String(longitudeForApi(bounds.getWest())),
            north: String(bounds.getNorth()),
            east: String(longitudeForApi(bounds.getEast())),
        });
        const controller = new AbortController();
        exploreRequestController = controller;
        mapElement.setAttribute("aria-busy", "true");
        exploreSummaryElement.hidden = false;
        exploreSummaryTextElement.textContent = "Söker i det synliga kartområdet...";

        try {
            const response = await fetch(`${EXPLORE_API_URL}?${query}`, {
                credentials: "same-origin",
                cache: "no-store",
                signal: controller.signal,
            });
            if (response.status === 401) {
                showNotice("Logga in på TurfRadar för att utforska kartan.", "info");
                window.location.replace("/turfradar/");
                return;
            }
            const data = await response.json();
            if (!response.ok) {
                throw new Error(data?.detail || `Utforska-API svarade med HTTP ${response.status}.`);
            }
            if (currentMode !== "explore" || controller.signal.aborted) return;
            hideNotice();
            latestExploreData = data;
            renderExploreData(data);
        } catch (error) {
            if (error.name === "AbortError") return;
            exploreSummaryElement.hidden = false;
            exploreSummaryTextElement.textContent = error instanceof Error
                ? error.message
                : "Utforska-kartan kunde inte hämtas.";
            showNotice(exploreSummaryTextElement.textContent, "error");
        } finally {
            if (exploreRequestController === controller) {
                exploreRequestController = null;
                mapElement.setAttribute("aria-busy", "false");
            }
        }
    }

    function scheduleExploreSearch() {
        if (exploreDebounceTimer) clearTimeout(exploreDebounceTimer);
        exploreDebounceTimer = setTimeout(() => {
            exploreDebounceTimer = null;
            requestExplore();
        }, EXPLORE_DEBOUNCE_MS);
    }

    function setMapMode(mode, persist = true) {
        const previousMode = currentMode;
        if (map) {
            const center = map.getCenter();
            sessionStorage.setItem(
                previousMode === "explore" ? EXPLORE_VIEW_KEY : RADAR_VIEW_KEY,
                JSON.stringify({ center: [center.lat, center.lng], zoom: map.getZoom() })
            );
        }
        currentMode = mode === "explore" ? "explore" : "radar";
        document.querySelector(".map-shell").dataset.mapMode = currentMode;
        if (currentMode === "explore" && selectedGhostPlayerId !== null) {
            clearGhostTrail();
        }
        localStorage.setItem(LAST_VIEW_KEY, currentMode);
        if (persist) {
            try {
                sessionStorage.setItem(MAP_MODE_KEY, currentMode);
            } catch (error) {
                console.error(error);
                showNotice("Kartläget kunde inte sparas i den här webbläsaren.", "error");
            }
        }
        document.getElementById("map-toolbar-title").textContent =
            currentMode === "explore" ? "Utforska" : "Radar";
        renderMapFilterControls();
        mapLegendElement.hidden = false;
        nearestElement.hidden = currentMode === "explore" || nearestElement.hidden;
        exploreSummaryElement.hidden = currentMode !== "explore";
        returnToRadarButton.hidden = currentMode !== "explore";
        updatedElement.hidden = currentMode === "explore";
        if (currentMode === "explore") {
            markerLayer?.clearLayers();
            if (exploreRequestController) exploreRequestController.abort();
            if (exploreDebounceTimer) clearTimeout(exploreDebounceTimer);
            renderSelectedTarget();
            if (map) requestExplore();
        } else {
            if (exploreRequestController) exploreRequestController.abort();
            latestExploreData = null;
            exploreLayer?.clearLayers();
            selectedLayer?.clearLayers();
            selectedTargetElement.hidden = true;
            if (latestRadarData) {
                renderMarkers(latestRadarData);
                renderNearestOutside(latestRadarData);
            }
        }
        modeElement.textContent = currentMode === "explore" ? "Utforska" : "Radar";
    }

    function clearSelectedTarget() {
        selectedTarget = null;
        try {
            sessionStorage.removeItem(MAP_TARGET_KEY);
        } catch (error) {
            console.error(error);
            showNotice("Den valda träffen kunde inte rensas från webbläsaren.", "error");
        }
        renderSelectedTarget();
        if (currentMode === "explore") requestExplore();
    }

    function setMapSettingsVisible(visible) {
        const panel = document.getElementById("map-settings-panel");
        const toggle = document.getElementById("map-settings-toggle");
        panel.hidden = !visible;
        toggle.setAttribute("aria-expanded", String(visible));
    }

    function renderMapSettings(user) {
        document.getElementById("map-settings-profile").textContent =
            user.name || user.turfName || "TurfRadar";
        document.getElementById("map-settings-meta").textContent =
            `Position ${formatAge(user.positionAgeSeconds)} · ${user.radarMode === "auto" ? "Auto" : `radie ${formatDistance(user.radiusM)}`}`;
        document.getElementById("map-radar-enabled").checked = Boolean(user.radarEnabled);
        document.getElementById("map-radar-unique").checked = Boolean(user.radarUniquePlayers);
        document.getElementById("map-radar-untaken").checked = Boolean(user.radarUntakenZones);
        document.getElementById("map-radar-assists").checked = Boolean(user.radarAssists);
        document.getElementById("map-push-enabled").checked = Boolean(user.pushEnabled);
        document.getElementById("map-push-unique").checked = Boolean(user.pushUniquePlayers);
        document.getElementById("map-push-ftt").checked = Boolean(user.pushFtt);
        document.getElementById("map-push-untaken").checked = Boolean(user.pushUntakenZones);
        document.getElementById("map-push-assists").checked = Boolean(user.pushAssists);

        document.querySelectorAll("[data-map-radius]").forEach(button => {
            const active = user.radarMode === "radius"
                && Number(button.dataset.mapRadius) === Number(user.radiusM);
            button.classList.toggle("active", active);
            button.setAttribute("aria-pressed", String(active));
        });
        document.querySelectorAll('[data-map-mode="auto"]').forEach(button => {
            const active = user.radarMode === "auto";
            button.classList.toggle("active", active);
            button.setAttribute("aria-pressed", String(active));
        });
    }

    async function updateMapSettings(payload) {
        if (mapSettingsRequestPending) return null;
        mapSettingsRequestPending = true;
        try {
            const response = await fetch("/turfradar/api/settings", {
                method: "PATCH",
                credentials: "same-origin",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(payload),
            });
            let data = null;
            try {
                data = await response.json();
            } catch {
                data = null;
            }
            if (!response.ok) throw new Error(data?.detail || `HTTP ${response.status}`);
            if (latestRadarData?.user) {
                latestRadarData.user = { ...latestRadarData.user, ...{
                    radiusM: data.radiusM,
                    radarEnabled: data.radarEnabled,
                    radarMode: data.radarMode,
                    radarUniquePlayers: data.radarUniquePlayers,
                    radarUntakenZones: data.radarUntakenZones,
                    radarAssists: data.radarAssists,
                    pushEnabled: data.pushEnabled,
                    pushUniquePlayers: data.pushUniquePlayers,
                    pushFtt: data.pushFtt,
                    pushUntakenZones: data.pushUntakenZones,
                    pushAssists: data.pushAssists,
                }};
                renderMapSettings(latestRadarData.user);
            }
            return data;
        } finally {
            mapSettingsRequestPending = false;
        }
    }

    async function loadRadar(triggerPulse) {
        mapElement.setAttribute("aria-busy", "true");
        let apiRequestPending = true;
        try {
            const response = await fetch(API_URL, {
                credentials: "same-origin",
                cache: "no-store",
            });
            apiRequestPending = false;
            if (response.status === 401) {
                showNotice("Logga in på TurfRadar för att visa kartan.", "info");
                window.location.replace("/turfradar/");
                return;
            }
            if (response.status === 409) {
                ageElement.textContent = "Ingen känd Turf-position";
                if (currentMode === "radar") {
                    showNotice("TurfRadar väntar på din position. Öppna Turf och vänta tills din position syns på kartan. När TurfRadar har fått positionen startar radarn automatiskt.", "info");
                }
                mapElement.setAttribute("aria-busy", "false");
                return;
            }
            if (!response.ok) {
                throw new Error(httpErrorMessage(response.status));
            }
            const data = await response.json();
            hideNotice();

            const user = data.user;
            renderMapSettings(user);
            modeElement.textContent = currentMode === "explore"
                ? "Utforska"
                : user.radarMode === "auto"
                ? "Auto"
                : `Fast radie · ${formatDistance(user.radiusM)}`;
            ageElement.textContent = `Position ${formatAge(user.positionAgeSeconds)}`;
            updatedElement.textContent = `Senast uppdaterad: ${new Date().toLocaleTimeString("sv-SE")}`;

            renderSearchArea(data, false);
            renderPlayer(data);
            latestRadarData = data;
            const nextViewportSignature = radarViewportSignature(data);
            let radarViewportUpdated = false;
            if (
                currentMode === "radar"
                && nextViewportSignature !== radarViewportSignatureValue
            ) {
                radarViewportUpdated = fitRadarToSearchArea(data, initialized);
                radarViewportSignatureValue = nextViewportSignature;
            }
            if (
                currentMode === "radar"
                && !selectedTarget
                && selectedGhostPlayerId === null
                && Date.now() >= manualNavigationUntil
                && !radarViewportUpdated
            ) {
                const latitude = Number(user.latitude);
                const longitude = Number(user.longitude);
                if (Number.isFinite(latitude) && Number.isFinite(longitude)) {
                    runProgrammaticMove(() => {
                        map.panTo([latitude, longitude], { animate: true, duration: 0.6 });
                    });
                }
            }
            if (
                currentMode === "explore"
                && !initialized
                && (!selectedTarget || selectedTarget.category === "assist")
            ) {
                centerOnPlayer(user);
            }
            if (currentMode === "radar") {
                renderMarkers(data);
                renderNearestOutside(data);
            }

            const positionSignature = `${user.positionUpdatedAt || ""}:${user.latitude}:${user.longitude}`;
            if (triggerPulse && initialized && lastPositionSignature !== positionSignature) {
                pulseSearchArea(data);
            }
            lastPositionSignature = positionSignature;
            initialized = true;
            mapElement.setAttribute("aria-busy", "false");
        } catch (error) {
            mapElement.setAttribute("aria-busy", "false");
            let message;
            if (apiRequestPending && error instanceof TypeError) {
                message = "Radar-API kunde inte nås. Kontrollera nätverksanslutningen.";
            } else if (error instanceof TypeError) {
                message = "Kartvyn kunde inte ritas.";
            } else {
                message = error instanceof Error
                    ? error.message
                    : "Ett okänt fel inträffade när radardata hämtades.";
            }
            showNotice(message, "error");
        }
    }

    if (typeof L === "undefined") {
        showNotice("Kartbiblioteket kunde inte laddas. Kontrollera nätverksanslutningen.", "error");
        mapElement.setAttribute("aria-busy", "false");
        return;
    }

    ensureMap();
    mapElement.addEventListener("click", event => {
        if (!(event.target instanceof Element)) return;
        const button = event.target.closest("[data-ghost-trail-player]");
        if (!button) return;
        event.preventDefault();
        event.stopPropagation();
        const latitude = Number(button.dataset.ghostTrailLatitude);
        const longitude = Number(button.dataset.ghostTrailLongitude);
        if (!validCoordinate({ latitude, longitude })) {
            showGhostTrailMessage("Spelarens position saknas eller är ogiltig.");
            return;
        }
        selectedTarget = {
            objectType: "player",
            category: "assist",
            turfId: button.dataset.ghostTrailPlayer,
            name: button.dataset.ghostTrailName,
            latitude,
            longitude,
        };
        try {
            sessionStorage.setItem(MAP_TARGET_KEY, JSON.stringify(selectedTarget));
        } catch (error) {
            console.error(error);
            showNotice("Spelarvalet kunde inte sparas i webbläsaren.", "error");
        }
        loadGhostTrail(button.dataset.ghostTrailPlayer, button.dataset.ghostTrailName);
    }, true);
    document.getElementById("toggle-map-filters").addEventListener("click", () => {
        const panel = document.getElementById("map-filter-panel");
        panel.hidden = !panel.hidden;
        document.getElementById("toggle-map-filters").setAttribute("aria-expanded", String(!panel.hidden));
    });
    clearSelectedTargetButton.addEventListener("click", clearSelectedTarget);
    if (returnToRadarButton) {
        returnToRadarButton.addEventListener("click", returnToRadar);
    }
    document.getElementById("map-settings-toggle").addEventListener("click", () => {
        const panel = document.getElementById("map-settings-panel");
        setMapSettingsVisible(panel.hidden);
    });
    document.querySelectorAll("[data-map-radius]").forEach(button => {
        button.addEventListener("click", async () => {
            try {
                await updateMapSettings({
                    radiusM: Number(button.dataset.mapRadius),
                    radarMode: "radius",
                });
            } catch (error) {
                showNotice(error instanceof Error ? error.message : "Inställningen kunde inte sparas.", "error");
            }
        });
    });
    document.querySelectorAll('[data-map-mode="auto"]').forEach(button => {
        button.addEventListener("click", async () => {
            try {
                await updateMapSettings({ radarMode: "auto" });
            } catch (error) {
                showNotice(error instanceof Error ? error.message : "Inställningen kunde inte sparas.", "error");
            }
        });
    });
    [
        ["map-radar-enabled", "radarEnabled"],
        ["map-radar-unique", "radarUniquePlayers"],
        ["map-radar-untaken", "radarUntakenZones"],
        ["map-radar-assists", "radarAssists"],
        ["map-push-enabled", "pushEnabled"],
        ["map-push-unique", "pushUniquePlayers"],
        ["map-push-ftt", "pushFtt"],
        ["map-push-untaken", "pushUntakenZones"],
        ["map-push-assists", "pushAssists"],
    ].forEach(([id, payloadKey]) => {
        document.getElementById(id).addEventListener("change", async event => {
            try {
                await updateMapSettings({ [payloadKey]: event.target.checked });
            } catch (error) {
                event.target.checked = !event.target.checked;
                showNotice(error instanceof Error ? error.message : "Inställningen kunde inte sparas.", "error");
            }
        });
    });
    ghostTrailCloseButton.addEventListener("click", clearGhostTrail);
    ghostTrailReturnButton.addEventListener("click", returnToRadar);
    setMapMode(currentMode, false);
    loadRadar(false);
    if (currentMode === "radar" && selectedTarget?.category === "assist") {
        loadGhostTrail(selectedTarget.turfId, selectedTarget.name);
    }
    setInterval(() => {
        if (document.hidden) return;
        loadRadar(true);
        if (selectedGhostPlayerId && !ghostTrailRequestController) {
            loadGhostTrail(selectedGhostPlayerId, selectedGhostPlayerName, true);
        }
    }, REFRESH_MS);
})();
