"use strict";

(() => {
    const scriptUrl = document.currentScript?.src;
    const versionMatch = scriptUrl
        ? new URL(scriptUrl).pathname.match(
            /^\/turfradar\/assets\/([a-f0-9]{16})\/version-check\.js$/,
        )
        : null;
    const currentVersion = versionMatch?.[1];
    const checkIntervalMs = 7 * 60 * 1000;
    let checking = false;
    let dismissedVersion = null;
    let detectedVersion = null;

    if (!currentVersion) {
        console.error("TurfRadar could not determine the loaded frontend version.");
        return;
    }

    const style = document.createElement("style");
    style.textContent = `
        .turfradar-update-banner {
            position: fixed;
            z-index: 10000;
            top: calc(10px + env(safe-area-inset-top));
            left: 50%;
            display: flex;
            width: min(620px, calc(100vw - 24px));
            align-items: center;
            gap: 14px;
            transform: translateX(-50%);
            padding: 14px 48px 14px 16px;
            border: 1px solid #34735d;
            border-radius: 7px;
            background: linear-gradient(110deg, #0b211d, #091918 60%, #0c211d);
            box-shadow: 0 8px 28px rgba(0, 0, 0, .48), 0 0 18px rgba(43, 210, 135, .12);
            color: #eef6ff;
            font: 14px/1.45 system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
        }
        .turfradar-update-banner[hidden] { display: none; }
        .turfradar-update-copy { display: grid; flex: 1; gap: 2px; }
        .turfradar-update-copy strong {
            color: #73f5b0;
            font: 700 15px "Courier New", ui-monospace, monospace;
        }
        .turfradar-update-copy span { color: #b6ccbf; }
        .turfradar-update-button {
            min-height: 42px;
            flex: 0 0 auto;
            border: 1px solid #73f5b0;
            border-radius: 6px;
            padding: 8px 12px;
            background: #123b2c;
            color: #d7ffe9;
            font: inherit;
            font-weight: 750;
            cursor: pointer;
        }
        .turfradar-update-button:focus-visible,
        .turfradar-update-dismiss:focus-visible {
            outline: 3px solid rgba(115, 245, 176, .55);
            outline-offset: 2px;
        }
        .turfradar-update-button:disabled { opacity: .7; cursor: wait; }
        .turfradar-update-dismiss {
            position: absolute;
            top: 5px;
            right: 7px;
            width: 34px;
            height: 34px;
            border: 0;
            background: transparent;
            color: #b6ccbf;
            font-size: 22px;
            cursor: pointer;
        }
        .turfradar-update-error { grid-column: 1 / -1; color: #ff8585; font-size: 12px; }
        @media (max-width: 480px) {
            .turfradar-update-banner { align-items: flex-start; flex-wrap: wrap; gap: 8px; }
            .turfradar-update-copy { flex-basis: calc(100% - 12px); padding-right: 12px; }
            .turfradar-update-button { min-height: 38px; }
        }
    `;
    document.head.appendChild(style);

    const banner = document.createElement("aside");
    banner.className = "turfradar-update-banner";
    banner.hidden = true;
    banner.setAttribute("role", "region");
    banner.setAttribute("aria-label", "TurfRadar-uppdatering");

    const copy = document.createElement("div");
    copy.className = "turfradar-update-copy";
    const heading = document.createElement("strong");
    heading.textContent = "Ny version av TurfRadar finns";
    const description = document.createElement("span");
    description.textContent = "Uppdatera för att få de senaste förbättringarna.";
    const error = document.createElement("span");
    error.className = "turfradar-update-error";
    error.setAttribute("role", "status");
    error.hidden = true;
    copy.append(heading, description, error);

    const updateButton = document.createElement("button");
    updateButton.className = "turfradar-update-button";
    updateButton.type = "button";
    updateButton.textContent = "Uppdatera";

    const dismissButton = document.createElement("button");
    dismissButton.className = "turfradar-update-dismiss";
    dismissButton.type = "button";
    dismissButton.setAttribute("aria-label", "Stäng uppdateringsmeddelandet");
    dismissButton.textContent = "×";

    banner.append(copy, updateButton, dismissButton);
    document.body.appendChild(banner);

    async function fetchLatestVersion() {
        const response = await fetch("/turfradar/version.json", {
            cache: "no-store",
            credentials: "same-origin",
            headers: { "Cache-Control": "no-cache" },
        });
        if (!response.ok) {
            throw new Error(`Version check returned HTTP ${response.status}.`);
        }

        const data = await response.json();
        if (typeof data.version !== "string" || data.version.length === 0) {
            throw new Error("Version response did not contain a valid version.");
        }
        return data.version;
    }

    async function checkForUpdate() {
        if (checking || document.visibilityState === "hidden") return;
        checking = true;
        try {
            const latestVersion = await fetchLatestVersion();
            detectedVersion = latestVersion;
            if (latestVersion === currentVersion) {
                banner.hidden = true;
                error.hidden = true;
                return;
            }
            if (latestVersion !== dismissedVersion) {
                error.hidden = true;
                banner.hidden = false;
            }
        } catch (requestError) {
            console.warn("TurfRadar version check failed.", requestError);
        } finally {
            checking = false;
        }
    }

    updateButton.addEventListener("click", async () => {
        if (checking) return;
        checking = true;
        updateButton.disabled = true;
        error.hidden = true;
        try {
            const latestVersion = await fetchLatestVersion();
            if (latestVersion === currentVersion) {
                banner.hidden = true;
                return;
            }
            window.location.reload();
        } catch (requestError) {
            console.warn("TurfRadar update could not be verified.", requestError);
            error.textContent = "Uppdateringen kunde inte kontrolleras. Kontrollera anslutningen och försök igen.";
            error.hidden = false;
        } finally {
            checking = false;
            updateButton.disabled = false;
        }
    });

    dismissButton.addEventListener("click", async () => {
        dismissedVersion = detectedVersion;
        banner.hidden = true;
    });

    window.addEventListener("focus", checkForUpdate);
    window.addEventListener("pageshow", checkForUpdate);
    document.addEventListener("visibilitychange", () => {
        if (document.visibilityState === "visible") checkForUpdate();
    });
    window.setInterval(checkForUpdate, checkIntervalMs);
    checkForUpdate();
})();
