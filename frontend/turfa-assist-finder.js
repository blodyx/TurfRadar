(async () => {
    /*
     * TurfRadar Assist Finder for Turfa
     *
     * Kör från TurfRadars bokmärke eller webbläsarens
     * Console när du är inloggad på Turfa.
     *
     * Scriptet:
     * - läser dina egna sessionssidor
     * - letar efter take_type = "assist"
     * - använder endast assists från 2017 och framåt
     * - samlar motspelarnas namn
     * - skickar inga namn eller sessionsdata till TurfRadar
     * - ändrar ingenting på Turfas server
     *
     * Resultatet finns bara i webbläsaren tills du
     * själv klistrar in namnlistan i TurfRadar.
     */

    const ASSIST_START_DATE =
        new Date("2017-01-01T00:00:00");

    /*
     * Fem parallella hämtningar är betydligt snabbare
     * än den gamla sekventiella versionen, men fortfarande
     * försiktigt jämfört med en stor parallell crawl.
     */
    const CONCURRENCY = 5;

    /*
     * Varje worker väntar lite före nästa request.
     */
    const DELAY_MS = 150;

    /*
     * Vid HTTP 429 pausas alla nya requests.
     */
    const RATE_LIMIT_PAUSE_MS = 30000;

    /*
     * Säkerhetsgränser.
     */
    const MAX_LIST_PAGES = 500;
    const MAX_SESSIONS = 50000;

    const sleep = ms =>
        new Promise(resolve => setTimeout(resolve, ms));

    const state = {
        stopped: false,
        rateLimitedUntil: 0,

        listPagesVisited: new Set(),
        sessionIds: new Set(),

        processed: 0,
        sessionsSinceStart: 0,
        sessionsBeforeStart: 0,
        assists: [],
        failed: [],

        sessionDates: new Map()
    };

    document.getElementById(
        "turfradar-assist-finder-panel"
    )?.remove();

    const progressPanel = document.createElement("section");
    progressPanel.id = "turfradar-assist-finder-panel";
    progressPanel.setAttribute("role", "region");
    progressPanel.setAttribute("aria-label", "Assistsökningens förlopp");
    progressPanel.style.cssText = [
        "position:fixed",
        "z-index:2147483647",
        "right:16px",
        "bottom:16px",
        "width:min(440px,calc(100vw - 32px))",
        "padding:16px",
        "border:1px solid #62d7ff",
        "border-radius:12px",
        "background:#101d2c",
        "color:#eef6ff",
        "box-shadow:0 8px 32px #0008",
        "font:14px/1.5 system-ui,sans-serif"
    ].join(";");

    const progressTitle = document.createElement("strong");
    progressTitle.textContent = "Assistsökning pågår";
    progressPanel.appendChild(progressTitle);

    const progressStatus = document.createElement("p");
    progressStatus.setAttribute("role", "status");
    progressStatus.setAttribute("aria-live", "polite");
    progressStatus.textContent = "Startar…";
    progressPanel.appendChild(progressStatus);

    const progressBar = document.createElement("progress");
    progressBar.setAttribute("aria-label", "Sökförlopp");
    progressBar.style.cssText = "display:block;width:100%;height:14px";
    progressPanel.appendChild(progressBar);
    (document.body || document.documentElement).appendChild(progressPanel);

    function updateProgress(message, current, total) {
        progressStatus.textContent = message;
        if (Number.isFinite(current) && Number.isFinite(total) && total > 0) {
            progressBar.max = total;
            progressBar.value = current;
        } else {
            progressBar.removeAttribute("max");
            progressBar.removeAttribute("value");
        }
    }

    updateProgress("Letar igenom dina sessionslistor på Turfa…");

    /*
     * Gör ett URL-värde absolut och kontrollera att
     * URL:en tillhör aktuell Turfa-origin.
     */
    function toLocalUrl(value) {
        try {
            const url = new URL(
                value,
                window.location.origin
            );

            if (
                url.origin !== window.location.origin
            ) {
                return null;
            }

            return url;
        } catch {
            return null;
        }
    }

    /*
     * Hämta ett numeriskt sessions-ID från en URL.
     *
     * Accepterar:
     * /session/2834
     *
     * Ignorerar delade sessionshashar:
     * /session/8fa251026f...
     */
    function getNumericSessionId(href) {
        const url = toLocalUrl(href);

        if (!url) {
            return null;
        }

        const match =
            url.pathname.match(
                /^\/session\/(\d+)\/?$/
            );

        if (!match) {
            return null;
        }

        const id = Number(match[1]);

        if (
            !Number.isSafeInteger(id) ||
            id <= 0
        ) {
            return null;
        }

        return id;
    }

    /*
     * Avgör om en URL verkar vara en sida i
     * sessionsöversiktens paginering.
     *
     * Scriptet börjar på /sessions och följer endast
     * länkar som också går till /sessions.
     */
    function isSessionListUrl(href) {
        const url = toLocalUrl(href);

        if (!url) {
            return false;
        }

        return (
            url.pathname === "/sessions" ||
            url.pathname === "/sessions/"
        );
    }

    /*
     * Vänta om servern tidigare svarat 429.
     */
    async function waitForRateLimit() {
        const remaining =
            state.rateLimitedUntil - Date.now();

        if (remaining > 0) {
            console.warn(
                "⏸️ Väntar",
                Math.ceil(remaining / 1000),
                "sekunder efter rate limit..."
            );

            await sleep(remaining);
        }
    }

    /*
     * Fetch med en försiktig automatisk paus vid 429.
     *
     * En URL provas högst tre gånger vid rate limit.
     */
    async function safeFetch(
        url,
        options = {},
        attempt = 1
    ) {
        await waitForRateLimit();

        const response = await fetch(
            url,
            {
                credentials: "same-origin",
                cache: "no-store",
                ...options
            }
        );

        if (response.status !== 429) {
            return response;
        }

        let pauseMs = RATE_LIMIT_PAUSE_MS;

        const retryAfter =
            response.headers.get("Retry-After");

        if (retryAfter) {
            const seconds = Number(retryAfter);

            if (
                Number.isFinite(seconds) &&
                seconds > 0
            ) {
                pauseMs = Math.max(
                    pauseMs,
                    seconds * 1000
                );
            }
        }

        state.rateLimitedUntil =
            Math.max(
                state.rateLimitedUntil,
                Date.now() + pauseMs
            );

        console.warn(
            `⚠️ HTTP 429 för ${url}. ` +
            `Pausar i ${Math.ceil(
                pauseMs / 1000
            )} sekunder.`
        );

        if (attempt >= 3) {
            throw new Error(
                "Turfa fortsätter svara HTTP 429"
            );
        }

        await waitForRateLimit();

        return safeFetch(
            url,
            options,
            attempt + 1
        );
    }

    /*
     * Extrahera JSON-objektet efter:
     *
     * window.MapConfig =
     *
     * Funktionen räknar klamrar och tar hänsyn till
     * strängar och escape-tecken. Detta är robustare
     * än ett enkelt regex för nästlad JSON.
     */
    function extractMapConfig(html) {
        const marker = "window.MapConfig";
        const markerIndex =
            html.indexOf(marker);

        if (markerIndex === -1) {
            return null;
        }

        const equalsIndex =
            html.indexOf("=", markerIndex);

        if (equalsIndex === -1) {
            return null;
        }

        const objectStart =
            html.indexOf("{", equalsIndex);

        if (objectStart === -1) {
            return null;
        }

        let depth = 0;
        let inString = false;
        let escaped = false;

        for (
            let i = objectStart;
            i < html.length;
            i++
        ) {
            const char = html[i];

            if (inString) {
                if (escaped) {
                    escaped = false;
                    continue;
                }

                if (char === "\\") {
                    escaped = true;
                    continue;
                }

                if (char === "\"") {
                    inString = false;
                }

                continue;
            }

            if (char === "\"") {
                inString = true;
                continue;
            }

            if (char === "{") {
                depth++;
                continue;
            }

            if (char === "}") {
                depth--;

                if (depth === 0) {
                    const json =
                        html.slice(
                            objectStart,
                            i + 1
                        );

                    try {
                        return JSON.parse(json);
                    } catch (error) {
                        console.warn(
                            "Kunde inte tolka MapConfig:",
                            error
                        );

                        return null;
                    }
                }
            }
        }

        return null;
    }

    /*
     * Läs sessionsdatum.
     *
     * Först används datumet från sessionens
     * zone-features.
     *
     * Om inga features finns används metadata i HTML
     * som fallback.
     */
    function getSessionDate(
        config,
        html
    ) {
        const features =
            config?.data?.sources?.session_zones
                ?.data?.features ?? [];

        const dates = features
            .map(
                feature =>
                    feature?.properties?.date
            )
            .filter(Boolean)
            .map(value => new Date(
                String(value).replace(
                    " ",
                    "T"
                )
            ))
            .filter(
                value =>
                    !Number.isNaN(value.getTime())
            );

        if (dates.length > 0) {
            dates.sort(
                (a, b) =>
                    a.getTime() - b.getTime()
            );

            return dates[0];
        }

        const metadataMatch =
            html.match(
                /📅\s*(\d{4}-\d{2}-\d{2}(?:\s+\d{2}:\d{2}(?::\d{2})?)?)/
            );

        if (!metadataMatch) {
            return null;
        }

        const parsed = new Date(
            metadataMatch[1].replace(
                " ",
                "T"
            )
        );

        return Number.isNaN(
            parsed.getTime()
        )
            ? null
            : parsed;
    }

    /*
     * Extrahera Assist-events från sessionens features.
     */
    function extractAssists(
        config,
        sessionId
    ) {
        const features =
            config?.data?.sources?.session_zones
                ?.data?.features ?? [];

        return features
            .map(
                feature =>
                    feature?.properties
            )
            .filter(Boolean)
            .filter(properties =>
                String(
                    properties.take_type ?? ""
                ).toLowerCase() === "assist"
            )
            .map(properties => {
                const dateValue =
                    properties.date ?? null;

                const parsedDate =
                    dateValue
                        ? new Date(
                            String(
                                dateValue
                            ).replace(
                                " ",
                                "T"
                            )
                        )
                        : null;

                return {
                    sessionId,
                    enemy:
                        properties.enemy ?? null,
                    zoneId:
                        properties.zone_id ?? null,
                    zoneName:
                        properties.zone_name ??
                        null,
                    date:
                        dateValue,
                    parsedDate
                };
            })
            .filter(assist => {
                if (
                    !assist.parsedDate ||
                    Number.isNaN(
                        assist.parsedDate
                            .getTime()
                    )
                ) {
                    return false;
                }

                return (
                    assist.parsedDate >=
                    ASSIST_START_DATE
                );
            })
            .map(assist => {
                const {
                    parsedDate,
                    ...safeAssist
                } = assist;

                return safeAssist;
            });
    }

    /*
     * Hämta alla sessionslistor.
     *
     * Scriptet följer pagination-länkar på /sessions
     * i stället för att gissa om Turfa använder:
     *
     * ?page=2
     * ?p=2
     * offset
     * eller något annat.
     */
    async function discoverSessions() {
        console.log(
            "🔎 Hittar dina Turfa-sessioner..."
        );
        updateProgress("Letar igenom dina sessionslistor på Turfa…");

        const startUrl =
            new URL(
                "/sessions",
                window.location.origin
            ).href;

        const queue = [startUrl];
        const queued = new Set(queue);

        while (
            queue.length > 0 &&
            !state.stopped
        ) {
            if (
                state.listPagesVisited.size >=
                MAX_LIST_PAGES
            ) {
                console.warn(
                    "Säkerhetsgränsen för " +
                    "sessionslistor nåddes."
                );

                break;
            }

            const pageUrl = queue.shift();

            if (
                state.listPagesVisited.has(
                    pageUrl
                )
            ) {
                continue;
            }

            state.listPagesVisited.add(
                pageUrl
            );

            let response;

            try {
                response =
                    await safeFetch(pageUrl);
            } catch (error) {
                console.error(
                    "Kunde inte läsa sessionslista:",
                    pageUrl,
                    error
                );

                state.failed.push({
                    type: "sessions-list",
                    url: pageUrl,
                    status: "fetch-error"
                });
                updateProgress(
                    `Kunde inte läsa en sessionslista. ` +
                    `${state.sessionIds.size} sessioner hittade hittills.`
                );

                continue;
            }

            if (!response.ok) {
                console.warn(
                    "Sessionslista gav HTTP",
                    response.status,
                    pageUrl
                );

                state.failed.push({
                    type: "sessions-list",
                    url: pageUrl,
                    status: response.status
                });
                updateProgress(
                    `Sessionslista gav HTTP ${response.status}. ` +
                    `${state.sessionIds.size} sessioner hittade hittills.`
                );

                continue;
            }

            const html =
                await response.text();

            const documentPage =
                new DOMParser()
                    .parseFromString(
                        html,
                        "text/html"
                    );

            const links =
                [
                    ...documentPage
                        .querySelectorAll(
                            "a[href]"
                        )
                ];

            let newSessionsOnPage = 0;

            for (const link of links) {
                const href =
                    link.getAttribute("href");

                if (!href) {
                    continue;
                }

                const sessionId =
                    getNumericSessionId(href);

                if (sessionId !== null) {
                    if (
                        !state.sessionIds.has(
                            sessionId
                        )
                    ) {
                        state.sessionIds.add(
                            sessionId
                        );

                        newSessionsOnPage++;
                    }

                    continue;
                }

                if (
                    isSessionListUrl(href)
                ) {
                    const absolute =
                        toLocalUrl(href)?.href;

                    if (
                        absolute &&
                        !queued.has(absolute) &&
                        !state.listPagesVisited
                            .has(absolute)
                    ) {
                        queued.add(absolute);
                        queue.push(absolute);
                    }
                }
            }

            console.log(
                `Sessionslista ${
                    state.listPagesVisited.size
                }: ` +
                `${newSessionsOnPage} nya sessioner, ` +
                `${state.sessionIds.size} totalt`
            );
            updateProgress(
                `Sessionssidor lästa: ${state.listPagesVisited.size}. ` +
                `${state.sessionIds.size} sessioner hittade.`
            );

            if (
                state.sessionIds.size >=
                MAX_SESSIONS
            ) {
                console.warn(
                    "Säkerhetsgränsen på " +
                    `${MAX_SESSIONS} sessioner nåddes.`
                );

                break;
            }

            await sleep(DELAY_MS);
        }

        return [
            ...state.sessionIds
        ].sort((a, b) => b - a);
    }

    /*
     * Bearbeta en sessionssida.
     */
    async function processSession(
        sessionId
    ) {
        const response = await safeFetch(
            `/session/${sessionId}`
        );

        if (!response.ok) {
            state.failed.push({
                type: "session",
                sessionId,
                status: response.status
            });

            return;
        }

        const html =
            await response.text();

        const config =
            extractMapConfig(html);

        if (!config) {
            state.failed.push({
                type: "session",
                sessionId,
                status: "no-map-config"
            });

            return;
        }

        const sessionDate =
            getSessionDate(config, html);

        if (sessionDate) {
            state.sessionDates.set(
                sessionId,
                sessionDate
            );
        }

        /*
         * Sessioner före 2017 behöver inte analyseras
         * för Assist, men datumet sparas för rapporten.
         */
        if (
            sessionDate &&
            sessionDate < ASSIST_START_DATE
        ) {
            state.sessionsBeforeStart++;
            return;
        }

        if (sessionDate) {
            state.sessionsSinceStart++;
        }

        const found =
            extractAssists(
                config,
                sessionId
            );

        if (found.length === 0) {
            return;
        }

        state.assists.push(...found);

        for (const assist of found) {
            console.log(
                "✅ ASSIST",
                `session ${assist.sessionId}`,
                "|",
                assist.date,
                "|",
                assist.enemy,
                "@",
                assist.zoneName
            );
        }

        /*
         * Uppdatera global backup löpande.
         */
        window.turfRadarAssistImport = {
            running: true,
            assists: [...state.assists],
            failed: [...state.failed]
        };
    }

    /*
     * Worker-pool.
     */
    async function runWorkers(
        sessionIds
    ) {
        let nextIndex = 0;

        const total =
            sessionIds.length;

        async function worker(workerNumber) {
            while (
                !state.stopped
            ) {
                const index =
                    nextIndex++;

                if (index >= total) {
                    return;
                }

                const sessionId =
                    sessionIds[index];

                try {
                    await processSession(
                        sessionId
                    );
                } catch (error) {
                    console.warn(
                        `Worker ${workerNumber}: ` +
                        `fel på session ${sessionId}`,
                        error
                    );

                    state.failed.push({
                        type: "session",
                        sessionId,
                        status: "fetch-error"
                    });
                }

                state.processed++;
                const sessionsWithoutDate =
                    state.processed -
                    state.sessionsSinceStart -
                    state.sessionsBeforeStart;
                updateProgress(
                    `Kontrollerade ${state.processed.toLocaleString("sv-SE")} / ` +
                    `${total.toLocaleString("sv-SE")} · ` +
                    `2017+: ${state.sessionsSinceStart.toLocaleString("sv-SE")} · ` +
                    `äldre: ${state.sessionsBeforeStart.toLocaleString("sv-SE")} · ` +
                    `datum okänt/oläsbart: ${sessionsWithoutDate.toLocaleString("sv-SE")} · ` +
                    `${state.assists.length.toLocaleString("sv-SE")} assist-event hittade`,
                    state.processed,
                    total
                );

                if (
                    state.processed % 25 === 0 ||
                    state.processed === total
                ) {
                    const percent =
                        (
                            state.processed /
                            total *
                            100
                        ).toFixed(1);

                    console.log(
                        `${percent}% | ` +
                        `${state.processed}/${total} ` +
                        "sessioner | " +
                        `${state.assists.length} ` +
                        "assist-events hittade"
                    );
                }

                await sleep(DELAY_MS);
            }
        }

        await Promise.all(
            Array.from(
                {
                    length: CONCURRENCY
                },
                (_, index) =>
                    worker(index + 1)
            )
        );
    }

    /*
     * Gör det möjligt att stoppa körningen manuellt:
     *
     * window.stopTurfRadarAssistFinder()
     */
    window.stopTurfRadarAssistFinder =
        () => {
            state.stopped = true;

            console.warn(
                "⏹️ TurfRadar Assist Finder stoppas."
            );
        };

    console.log(
        "=== TURFRADAR ASSIST FINDER ==="
    );

    console.log(
        "Söker endast efter Assist från " +
        "2017-01-01 och framåt."
    );

    console.log(
        `Parallella workers: ${CONCURRENCY}`
    );

    console.log(
        "Stoppa vid behov med:"
    );

    console.log(
        "window.stopTurfRadarAssistFinder()"
    );

    console.log("");

    /*
     * Steg 1: hitta sessions-ID:n.
     */
    const sessionIds =
        await discoverSessions();

    if (sessionIds.length === 0) {
        updateProgress(
            "Inga sessioner hittades. Kontrollera att du är inloggad på Turfa."
        );
        console.error(
            "Inga numeriska sessioner hittades."
        );

        console.error(
            "Kontrollera att du är inloggad på " +
            "Turfa och kan se /sessions."
        );

        return;
    }

    console.log("");
    console.log(
        "✅ Sessionslistan klar."
    );

    console.log(
        "Sessioner hittade:",
        sessionIds.length
    );
    updateProgress(
        `Hittade ${sessionIds.length.toLocaleString("sv-SE")} sessioner. Börjar läsa dem…`,
        0,
        sessionIds.length
    );

    console.log(
        "Högsta sessions-ID:",
        Math.max(...sessionIds)
    );

    console.log(
        "Lägsta sessions-ID:",
        Math.min(...sessionIds)
    );

    console.log("");
    console.log(
        "🔎 Söker efter Assist..."
    );

    /*
     * Steg 2: läs sessionerna.
     */
    await runWorkers(sessionIds);

    /*
     * Deduplicera identiska Assist-events.
     */
    const uniqueEvents = [
        ...new Map(
            state.assists.map(assist => [
                [
                    assist.sessionId,
                    assist.zoneId,
                    assist.date,
                    assist.enemy
                ].join("|"),
                assist
            ])
        ).values()
    ].sort((a, b) =>
        String(b.date)
            .localeCompare(
                String(a.date)
            )
    );

    /*
     * Deduplicera spelarnamn case-insensitivt,
     * men behåll den första skrivningen vi såg.
     */
    const playerMap = new Map();

    for (const assist of uniqueEvents) {
        const enemy =
            String(
                assist.enemy ?? ""
            ).trim();

        if (!enemy) {
            continue;
        }

        const key =
            enemy.toLocaleLowerCase("sv");

        if (!playerMap.has(key)) {
            playerMap.set(
                key,
                enemy
            );
        }
    }

    const players = [
        ...playerMap.values()
    ].sort((a, b) =>
        a.localeCompare(
            b,
            "sv",
            {
                sensitivity: "base"
            }
        )
    );

    /*
     * Hitta sessionsgränser baserat på faktiska datum.
     */
    const datedSessions = [
        ...state.sessionDates.entries()
    ]
        .map(
            ([sessionId, date]) => ({
                sessionId,
                date
            })
        )
        .filter(
            item =>
                item.date instanceof Date &&
                !Number.isNaN(
                    item.date.getTime()
                )
        )
        .sort(
            (a, b) =>
                a.date.getTime() -
                b.date.getTime()
        );

    const sessionsFrom2017 =
        datedSessions.filter(
            item =>
                item.date >=
                ASSIST_START_DATE
        );

    const firstRelevant =
        sessionsFrom2017[0] ?? null;

    const latestRelevant =
        sessionsFrom2017[
            sessionsFrom2017.length - 1
        ] ?? null;

    window.turfRadarAssistImport = {
        running: false,

        events: uniqueEvents,
        players,

        failed: [...state.failed],

        sessionCount:
            sessionIds.length,

        processed:
            state.processed,

        firstRelevantSession:
            firstRelevant,

        latestRelevantSession:
            latestRelevant
    };

    console.log("");
    console.log("============================");
    console.log("            KLART");
    console.log("============================");

    console.log(
        "Sessioner hittade:",
        sessionIds.length
    );

    console.log(
        "Sessioner bearbetade:",
        state.processed
    );

    if (firstRelevant) {
        console.log(
            "Första session från 2017:",
            firstRelevant.sessionId,
            firstRelevant.date
                .toISOString()
                .slice(0, 10)
        );
    }

    if (latestRelevant) {
        console.log(
            "Senaste session:",
            latestRelevant.sessionId,
            latestRelevant.date
                .toISOString()
                .slice(0, 10)
        );
    }

    console.log(
        "Assist-events:",
        uniqueEvents.length
    );

    console.log(
        "Unika assistspelare:",
        players.length
    );

    console.log(
        "Misslyckade hämtningar:",
        state.failed.length
    );

    console.log("");
    console.log(
        "=== ASSIST-EVENTS ==="
    );

    console.table(uniqueEvents);

    console.log("");
    console.log(
        "=== NAMNLISTA FÖR TURFRADAR ==="
    );

    console.log("");
    console.log(
        players.join("\n")
    );

    function showResultPanel(names) {
        document.getElementById(
            "turfradar-assist-finder-panel"
        )?.remove();

        const panel = document.createElement("section");
        panel.id = "turfradar-assist-finder-panel";
        panel.setAttribute("role", "region");
        panel.setAttribute("aria-label", "Assisthämtning klar");
        panel.style.cssText = [
            "position:fixed",
            "z-index:2147483647",
            "right:16px",
            "bottom:16px",
            "width:min(440px,calc(100vw - 32px))",
            "max-height:80vh",
            "overflow:auto",
            "padding:16px",
            "border:1px solid #62d7ff",
            "border-radius:12px",
            "background:#101d2c",
            "color:#eef6ff",
            "box-shadow:0 8px 32px #0008",
            "font:14px/1.5 system-ui,sans-serif"
        ].join(";");

        const heading = document.createElement("h2");
        heading.textContent = "Assisthämtning klar";
        heading.style.cssText = "margin:0 0 8px;font-size:18px";
        panel.appendChild(heading);

        const summary = document.createElement("p");
        summary.textContent =
            `${names.length} unika spelarnamn hittades. ` +
            "Kopiera listan och klistra in den i TurfRadar.";
        panel.appendChild(summary);

        const textarea = document.createElement("textarea");
        textarea.readOnly = true;
        textarea.value = names.join("\n");
        textarea.setAttribute("aria-label", "Hittade spelarnamn");
        textarea.style.cssText = [
            "display:block",
            "width:100%",
            "height:180px",
            "box-sizing:border-box",
            "padding:8px",
            "border:1px solid #456",
            "border-radius:6px",
            "background:#07111f",
            "color:#eef6ff",
            "font:13px/1.4 monospace"
        ].join(";");
        panel.appendChild(textarea);

        const status = document.createElement("p");
        status.setAttribute("role", "status");
        status.textContent = "Namnlistan finns också i urklippet om kopieringen lyckades.";
        panel.appendChild(status);

        const copyButton = document.createElement("button");
        copyButton.type = "button";
        copyButton.textContent = "Kopiera namnlistan";
        copyButton.style.cssText = [
            "min-height:40px",
            "padding:8px 12px",
            "border:1px solid #62d7ff",
            "border-radius:6px",
            "background:#147ea8",
            "color:#fff",
            "font:inherit",
            "font-weight:700",
            "cursor:pointer"
        ].join(";");
        copyButton.addEventListener("click", async () => {
            try {
                await navigator.clipboard.writeText(textarea.value);
                status.textContent =
                    "Kopierat. Klistra in listan under Historik → Assist i TurfRadar.";
            } catch {
                textarea.focus();
                textarea.select();
                status.textContent =
                    "Markera namnlistan och kopiera den manuellt.";
            }
        });
        panel.appendChild(copyButton);

        const closeButton = document.createElement("button");
        closeButton.type = "button";
        closeButton.textContent = "Stäng";
        closeButton.style.cssText = [
            "min-height:40px",
            "margin-left:8px",
            "padding:8px 12px",
            "border:1px solid #456",
            "border-radius:6px",
            "background:#07111f",
            "color:#eef6ff",
            "font:inherit",
            "cursor:pointer"
        ].join(";");
        closeButton.addEventListener("click", () => panel.remove());
        panel.appendChild(closeButton);

        document.body.appendChild(panel);
        return status;
    }

    const copyStatus = showResultPanel(players);

    try {
        await navigator.clipboard.writeText(
            players.join("\n")
        );

        copyStatus.textContent =
            "Namnlistan kopierades. Klistra in den i TurfRadar under Historik → Assist.";
    } catch {
        copyStatus.textContent =
            "Klicka på Kopiera namnlistan, eller markera listan för manuell kopiering.";
    }

    console.log("");
    console.log(
        "Hela resultatet finns i:"
    );

    console.log(
        "window.turfRadarAssistImport"
    );
})();