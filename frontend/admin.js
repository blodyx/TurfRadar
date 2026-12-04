const fmt = new Intl.NumberFormat("sv-SE");
const nameCollator = new Intl.Collator("sv-SE", { sensitivity: "accent" });
const tableNames = [
    "zones", "users", "user_auth", "user_sessions", "auth_challenges",
    "auth_tokens", "push_subscriptions", "system_state", "user_medals",
    "user_taken_players", "user_taken_zones", "user_taken_regions",
    "user_taken_countries", "turfa_taken_players", "user_assists",
    "radar_player_state", "radar_ftt_state", "radar_untaken_zone_state",
    "user_assisted_players", "radar_assist_state", "visible_players",
    "error_logs",
];
let users = [];
let sortState = null;

function age(seconds) {
    if (seconds === null || seconds === undefined) return "aldrig";
    if (seconds < 60) return `${seconds} s`;
    if (seconds < 3600) return `${Math.floor(seconds / 60)} m`;
    if (seconds < 86400) return `${Math.floor(seconds / 3600)} h`;
    return `${Math.floor(seconds / 86400)} d`;
}

function setText(id, value) {
    document.getElementById(id).textContent = value;
}

function updateStatus(className, message) {
    const status = document.getElementById("systemStatus");
    status.className = `status ${className}`;
    status.querySelector("span:last-child").textContent = message;
}

function userSortValue(user, key) {
    return user[key];
}

function compareUsers(a, b) {
    const aValue = userSortValue(a, sortState.key);
    const bValue = userSortValue(b, sortState.key);
    const aMissing = aValue === null || aValue === undefined;
    const bMissing = bValue === null || bValue === undefined;

    if (aMissing !== bMissing) return aMissing ? 1 : -1;
    if (aMissing) return nameCollator.compare(a.turf_name, b.turf_name);

    let comparison;
    if (typeof aValue === "number" && typeof bValue === "number") {
        comparison = aValue - bValue;
    } else if (typeof aValue === "boolean" && typeof bValue === "boolean") {
        comparison = Number(aValue) - Number(bValue);
    } else {
        comparison = nameCollator.compare(String(aValue), String(bValue));
    }

    if (comparison === 0) {
        return nameCollator.compare(a.turf_name, b.turf_name);
    }
    return sortState.direction === "asc" ? comparison : -comparison;
}

function updateSortIndicators() {
    for (const header of document.querySelectorAll("th[data-sort-key]")) {
        const key = header.dataset.sortKey;
        const indicator = header.querySelector(".sort-indicator");
        const active = sortState?.key === key;
        header.setAttribute(
            "aria-sort",
            active
                ? (sortState.direction === "asc" ? "ascending" : "descending")
                : "none",
        );
        indicator.textContent = active
            ? (sortState.direction === "asc" ? " ▲" : " ▼")
            : "";
    }
}

function appendTextCell(row, value, className = "") {
    const cell = document.createElement("td");
    cell.textContent = value;
    if (className) cell.className = className;
    row.appendChild(cell);
    return cell;
}

function appendBadge(container, label, style) {
    const badge = document.createElement("span");
    badge.className = `badge ${style}`;
    badge.textContent = label;
    container.appendChild(badge);
    return badge;
}

function radarModeBadge(user) {
    if (user.radar_mode === "auto") {
        return { label: "A", description: "Auto" };
    }

    const radius = Number(user.radius_m);
    if (
        user.radius_m === null
        || user.radius_m === undefined
        || !Number.isFinite(radius)
    ) {
        return { label: "?", description: "Okänt radarläge" };
    }

    const labels = { 500: "K", 1000: "1", 2000: "2", 5000: "5" };
    return {
        label: labels[radius] || fmt.format(radius),
        description: radius >= 1000
            ? `${fmt.format(radius / 1000)} km`
            : `${fmt.format(radius)} m`,
    };
}

function renderUsers() {
    const body = document.getElementById("usersTable");
    const rows = sortState ? [...users].sort(compareUsers) : users;
    const fragment = document.createDocumentFragment();

    for (const user of rows) {
        const row = document.createElement("tr");
        const nameCell = document.createElement("td");
        const name = document.createElement("strong");
        name.textContent = user.turf_name;
        const id = document.createElement("span");
        id.className = "muted";
        id.textContent = user.turf_user_id;
        nameCell.append(name, document.createElement("br"), id);
        row.appendChild(nameCell);

        const statusCell = document.createElement("td");
        statusCell.className = "user-status";
        appendBadge(statusCell, user.radar_enabled ? "På" : "Av", user.radar_enabled ? "on" : "off");
        const mode = radarModeBadge(user);
        const modeBadge = appendBadge(statusCell, mode.label, "mode");
        modeBadge.title = mode.description;
        modeBadge.setAttribute("aria-label", `Radarläge: ${mode.description}`);
        if (user.radar_unique_players) appendBadge(statusCell, "UT", "on");
        if (user.radar_untaken_zones) appendBadge(statusCell, "Zoner", "on");
        if (user.radar_assists) appendBadge(statusCell, "Assist", "on");
        row.appendChild(statusCell);

        appendTextCell(
            row,
            age(user.position_age_seconds),
            user.position_age_seconds === null ? "muted" : "",
        );
        appendTextCell(row, fmt.format(user.taken_players));
        const geography = appendTextCell(
            row,
            [
                user.taken_zones,
                user.taken_areas,
                user.taken_regions,
                user.taken_countries,
            ].map(value => fmt.format(value)).join("/"),
            "geography-counts",
        );
        geography.title = "Zoner / kommuner / regioner / länder";
        appendTextCell(
            row,
            fmt.format(user.assists),
            user.assists > 0 ? "" : "muted",
        );
        appendTextCell(
            row,
            fmt.format(user.push_subscriptions),
            user.push_subscriptions > 0 ? "" : "muted",
        );
        const activity = appendTextCell(
            row,
            age(user.last_active_age_seconds),
            user.last_active_age_seconds === null ? "muted" : "",
        );
        if (user.last_active_at) {
            activity.title = new Date(user.last_active_at).toLocaleString("sv-SE");
        }

        fragment.appendChild(row);
    }

    body.replaceChildren(fragment);
    updateSortIndicators();
}

function renderWorkers(items) {
    const container = document.getElementById("workerState");
    container.replaceChildren();

    const heading = document.createElement("div");
    heading.className = "worker worker-heading";
    for (const value of ["Worker / nyckel", "Värde / status", "Ålder"]) {
        const cell = document.createElement("span");
        cell.textContent = value;
        heading.appendChild(cell);
    }
    container.appendChild(heading);

    for (const item of items) {
        const row = document.createElement("div");
        row.className = "worker";
        const key = document.createElement("span");
        key.className = "worker-key";
        key.textContent = item.key;
        const value = document.createElement("span");
        value.className = "worker-value";
        value.textContent = item.value;
        const itemAge = document.createElement("span");
        itemAge.className = "worker-age";
        itemAge.textContent = age(item.age_seconds);
        row.append(key, value, itemAge);
        container.appendChild(row);
    }
}

function renderErrors(items) {
    const container = document.getElementById("errorLogs");
    container.replaceChildren();

    if (!items.length) {
        const empty = document.createElement("p");
        empty.className = "muted";
        empty.textContent = "Inga fel har registrerats.";
        container.appendChild(empty);
        return;
    }

    for (const item of items) {
        const row = document.createElement("details");
        row.className = "error-log";

        const meta = document.createElement("span");
        meta.className = "error-log-meta";
        const timestamp = new Date(item.created_at).toLocaleString("sv-SE");
        const request = item.http_method && item.http_path
            ? `${item.http_method} ${item.http_path}`
            : null;
        const status = item.status_code ? `HTTP ${item.status_code}` : null;
        meta.textContent = [timestamp, item.source, request, status]
            .filter(Boolean)
            .join(" · ");

        const summary = document.createElement("summary");
        summary.className = "error-log-summary";
        const title = document.createElement("strong");
        title.className = "error-log-title";
        title.textContent = item.error_type;

        const message = document.createElement("p");
        message.className = "error-log-message";
        message.textContent = item.message;

        summary.append(title, meta);
        row.append(summary, message);
        container.appendChild(row);
    }
}

function renderAuthFunnel(funnel) {
    const values = {
        funnelAttempts: funnel.registration_attempt,
        funnelFound: funnel.turf_account_found,
        funnelNotFound: funnel.turf_account_not_found,
        funnelLookupFailed: funnel.turf_lookup_failed,
        funnelSent: funnel.magic_link_sent,
        funnelVerified: funnel.magic_link_verified,
    };
    for (const [id, value] of Object.entries(values)) {
        setText(id, fmt.format(value || 0));
    }
}

function renderTables(tables) {
    const body = document.getElementById("tablesTable");
    const fragment = document.createDocumentFragment();

    for (const table of tables.filter(item => tableNames.includes(item.table_name))) {
        const row = document.createElement("tr");
        appendTextCell(row, table.table_name);
        appendTextCell(row, fmt.format(table.estimated_rows));
        appendTextCell(row, table.total_size);
        fragment.appendChild(row);
    }

    body.replaceChildren(fragment);
}

function renderStatus(data) {
    setText("dbSize", data.database.database_size);
    setText("zoneCount", fmt.format(data.zones.zones));
    setText("ownedZones", fmt.format(data.zones.owned_zones));
    setText("userCount", fmt.format(data.system.users));
    setText("visiblePlayers", fmt.format(data.radar.visibleUniquePlayers));
    setText("fttCandidates", fmt.format(data.zones.ftt_candidates));

    const latestTakeover = document.getElementById("latestTakeover");
    latestTakeover.textContent = age(data.zones.latest_takeover_age_seconds);
    latestTakeover.title = data.zones.latest_takeover_at
        ? new Date(data.zones.latest_takeover_at).toLocaleString("sv-SE")
        : "";

    if (
        sortState === null
        && data.users.some(user =>
            user.last_active_age_seconds !== null
            && user.last_active_age_seconds !== undefined
        )
    ) {
        sortState = { key: "last_active_age_seconds", direction: "asc" };
    }

    users = data.users;
    renderUsers();
    renderWorkers(data.systemState);
    renderErrors(data.errors);
    renderAuthFunnel(data.authFunnel);
    renderTables(data.tables);
    updateStatus("ok", "Admin-API svarar");
    setText("lastRefresh", `Uppdaterad ${new Date().toLocaleTimeString("sv-SE")}`);
}

function setupSorting() {
    for (const header of document.querySelectorAll("th[data-sort-key]")) {
        header.querySelector("button").addEventListener("click", () => {
            const key = header.dataset.sortKey;
            if (sortState?.key === key) {
                sortState.direction = sortState.direction === "asc" ? "desc" : "asc";
            } else {
                sortState = {
                    key,
                    direction: [
                        "turf_name",
                        "position_age_seconds",
                        "last_active_age_seconds",
                    ].includes(key) ? "asc" : "desc",
                };
            }
            renderUsers();
        });
    }
}

async function loadStatus() {
    try {
        const response = await fetch("./api/admin/status", {
            credentials: "include",
            cache: "no-store",
        });
        if (response.status === 401) {
            window.location.href = "./";
            return;
        }
        if (response.status === 403) {
            updateStatus("warn", "Ingen adminbehörighet");
            return;
        }
        if (!response.ok) throw new Error(`HTTP ${response.status}`);

        renderStatus(await response.json());
    } catch (error) {
        console.error(error);
        updateStatus("error", "Adminstatus kunde inte hämtas");
    }
}

setupSorting();
loadStatus();
setInterval(loadStatus, 30000);
