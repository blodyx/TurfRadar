"use strict";

const fmt = new Intl.NumberFormat("sv-SE");
const collator = new Intl.Collator("sv-SE", { sensitivity: "accent" });
const imports = [["imported_ut", "UT"], ["imported_zones", "Zoner"], ["imported_assists", "Assist"]];
const columns = [
    ["turf_name", "Turfare"], ["radar_enabled", "Radar"], ["position_age_seconds", "Position"],
    ["taken_players", "Tagna UT"], ["taken_zones", "Zoner / kommuner / regioner / länder"],
    ["assists", "Assist"], ["push_subscriptions", "Push"],
    [null, "Importerad historik"], ["last_active_age_seconds", "Senast aktiv"],
];

function filterPlayers(items, query, filter) {
    const needle = query.trim().toLocaleLowerCase("sv-SE");
    return items.filter(user => {
        const matches = !needle || user.turf_name.toLocaleLowerCase("sv-SE").includes(needle)
            || String(user.turf_user_id).includes(needle);
        return matches && (filter === "none"
            ? imports.every(([key]) => !user[key]) : !filter || Boolean(user[filter]));
    });
}

function comparePlayers(a, b, key, direction) {
    const left = a[key], right = b[key];
    if ((left == null) !== (right == null)) return left == null ? 1 : -1;
    const ordered = left == null ? 0 : typeof left === "number" || typeof left === "boolean"
        ? Number(left) - Number(right) : collator.compare(String(left), String(right));
    return direction * ordered || collator.compare(a.turf_name, b.turf_name);
}

function age(seconds) {
    if (seconds == null) return "–";
    const value = Math.max(0, seconds);
    if (value < 60) return `${value} s`;
    if (value < 3600) return `${Math.floor(value / 60)} m`;
    if (value < 86400) return `${Math.floor(value / 3600)} h`;
    return `${Math.floor(value / 86400)} d`;
}

function element(tag, value, css) {
    const node = document.createElement(tag);
    if (value != null) node.textContent = value;
    if (css) node.className = css;
    return node;
}

function row(cells) {
    const tr = element("tr");
    for (const value of cells) tr.append(element("td", value));
    return tr;
}

function cards(container, entries, className) {
    container.replaceChildren(...entries.map(([label, value]) => {
        const item = element("div", null, className);
        item.append(element("span", label, "label"), element("strong", value, className ? "value" : ""));
        return item;
    }));
}

function showErrors(container, errors) {
    if (!errors.length) {
        container.replaceChildren(element("p", "Inga registrerade fel.", "admin-note"));
        return;
    }
    const open = new Set([...container.querySelectorAll("details[open]")].map(node => node.dataset.errorId));
    container.replaceChildren(...errors.map(error => {
        const details = element("details", null, "error-log");
        details.dataset.errorId = String(error.id);
        details.open = open.has(details.dataset.errorId);
        const summary = element("summary", null, "error-log-summary");
        const request = error.http_method && error.http_path ? `${error.http_method} ${error.http_path}` : "";
        const meta = [new Date(error.created_at).toLocaleString("sv-SE"), error.source, request,
            error.status_code ? `HTTP ${error.status_code}` : ""].filter(Boolean).join(" · ");
        summary.append(element("strong", error.error_type, "error-log-title"), element("span", meta, "error-log-meta"));
        details.append(summary, element("p", error.message, "error-log-message"));
        return details;
    }));
}

function renderOverview(data, get) {
    const ratio = value => `${fmt.format(value)} / ${fmt.format(data.activity.users)}`;
    cards(get("metrics"), [
        ["Senaste takeover", age(data.zones.latest_takeover_age_seconds)],
        ["Aktiva konton senaste 7 dagarna", ratio(data.activity.active_7d)],
        ["Registrerade konton", fmt.format(data.system.users)],
        ["Aktiva UT-träffar", fmt.format(data.radar.visibleUniquePlayers)],
        ["FTT-kandidater", fmt.format(data.zones.ftt_candidates)],
        ["Ägda zoner", `${fmt.format(data.zones.owned_zones)} / ${fmt.format(data.zones.zones)}`],
    ], "card");
    cards(get("imports"), imports.map(([key, label]) => [label, ratio(data.activity[key])]));
    get("system-values").replaceChildren(...data.systemState.map(item => row([item.key, item.value, age(item.age_seconds)])));
    showErrors(get("errors"), data.errors);
    cards(get("auth-funnel"), [
        ["registration_attempt", "Försök"], ["turf_account_found", "Turf-konto hittat"],
        ["turf_account_not_found", "Inget konto hittat"], ["turf_lookup_failed", "Turf lookup-fel"],
        ["magic_link_sent", "Magic link skickad"], ["magic_link_verified", "Magic link verifierad"],
    ].map(([key, label]) => [label, fmt.format(data.authFunnel[key] ?? 0)]));
    get("db-size").textContent = data.database.database_size;
    get("db-tables").replaceChildren(...data.tables.map(item => row([
        item.table_name, fmt.format(item.estimated_rows), item.total_size,
    ])));
}

function setupAdmin() {
    const get = id => document.getElementById(id);
    const players = document.body.dataset.adminView === "players";
    const content = get("admin-content");
    const status = get("admin-status");
    let users = [], busy = false;
    let sort = "last_active_age_seconds", direction = 1;
    const headers = new Map();

    function renderPlayers() {
        const matched = filterPlayers(users, get("player-search").value, get("import-filter").value);
        matched.sort((a, b) => comparePlayers(a, b, sort, direction));
        get("player-count").textContent = matched.length
            ? `Visar ${fmt.format(matched.length)} av ${fmt.format(users.length)} spelare.`
            : "Inga spelare matchar.";
        for (const [key, th] of headers) th.setAttribute("aria-sort", key !== sort
            ? "none" : direction === 1 ? "ascending" : "descending");
        get("player-rows").replaceChildren(...matched.map(user => {
            const mode = user.radar_mode === "auto" ? "Auto" : `${fmt.format(user.radius_m)} m`;
            const enabled = [user.radar_unique_players && "UT", user.radar_untaken_zones && "Zoner",
                user.radar_assists && "Assist"].filter(Boolean);
            const radar = [user.radar_enabled ? "På" : "Av", mode, ...enabled].join(" · ");
            const geography = [user.taken_zones, user.taken_areas, user.taken_regions, user.taken_countries]
                .map(value => fmt.format(value)).join(" / ");
            const imported = imports.filter(([key]) => user[key]).map(([, label]) => label).join(" · ");
            const tr = row([null, radar, age(user.position_age_seconds), fmt.format(user.taken_players),
                geography, fmt.format(user.assists), fmt.format(user.push_subscriptions), imported || "–",
                age(user.last_active_age_seconds)]);
            tr.firstElementChild.append(element("strong", user.turf_name), element("br"),
                element("span", user.turf_user_id, "muted"));
            return tr;
        }));
    }

    async function load() {
        if (busy) return;
        busy = true;
        if (players) get("refresh-players").disabled = true;
        try {
            const mode = players ? "players" : "overview";
            const response = await fetch(`./api/admin/status?view=${mode}`, { credentials: "same-origin", cache: "no-store" });
            if (response.status === 401 || response.status === 403) {
                content.hidden = true;
                if (players) { users = []; renderPlayers(); }
                if (response.status === 401) window.location.replace("./?view=list");
                status.textContent = "Ingen adminbehörighet";
                return;
            }
            if (!response.ok) throw new Error(`HTTP ${response.status}`);
            const data = await response.json();
            if (players) { users = data.users; renderPlayers(); }
            else renderOverview(data, get);
            content.hidden = false;
            status.textContent = `Uppdaterad ${new Date().toLocaleTimeString("sv-SE")}`;
        } catch (error) {
            console.error(error);
            status.textContent = "Kunde inte uppdatera admindata.";
        } finally {
            busy = false;
            if (players) get("refresh-players").disabled = false;
        }
    }

    if (players) {
        get("player-columns").replaceChildren(...columns.map(([key, label]) => {
            const th = element("th", key ? null : label);
            th.scope = "col";
            if (key) {
                headers.set(key, th);
                const button = element("button", label, "sort-button");
                button.type = "button";
                button.addEventListener("click", () => {
                    direction = sort === key ? -direction : 1;
                    sort = key;
                    renderPlayers();
                });
                th.append(button);
            }
            return th;
        }));
        get("player-search").addEventListener("input", renderPlayers);
        get("import-filter").addEventListener("change", renderPlayers);
        get("refresh-players").addEventListener("click", load);
    } else {
        setInterval(() => { if (!document.hidden) load(); }, 30000);
    }
    window.addEventListener("pageshow", event => {
        if (event.persisted) { content.hidden = true; load(); }
    });
    load();
}

if (typeof document !== "undefined") setupAdmin();
if (typeof module !== "undefined") module.exports = { age, filterPlayers, comparePlayers };
