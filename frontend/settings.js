"use strict";

(() => {
    const api = "/turfradar/api";
    const list = "/turfradar/?view=list";
    const panel = document.getElementById("shared-settings");
    const status = document.getElementById("settings-status");
    const retry = document.getElementById("settings-retry");
    const inputs = [...panel.querySelectorAll("[data-setting]")];
    const ranges = [...panel.querySelectorAll("[data-radius], [data-mode]")];
    const push = document.getElementById("settings-enable-push");
    const pushStatus = document.getElementById("settings-device-push");
    let deviceState = "checking";
    let deviceCheck = 0;
    const logout = document.getElementById("settings-logout");
    let settings = null;
    let busy = false;

    async function request(path, options) {
        const response = await fetch(`${api}${path}`, {
            credentials: "same-origin", cache: "no-store", ...options,
        });
        if (response.status === 401) {
            location.replace(list);
            throw new Error("Logga in för att ändra inställningarna.");
        }
        if (!response.ok) throw new Error(`Åtgärden misslyckades (HTTP ${response.status}).`);
        return response.json();
    }

    function render() {
        for (const input of inputs) input.checked = Boolean(settings[input.dataset.setting]);
        for (const button of ranges) {
            const active = button.dataset.mode === "auto"
                ? settings.radarMode === "auto"
                : settings.radarMode === "radius" && settings.radiusM === Number(button.dataset.radius);
            button.classList.toggle("active", active);
            button.setAttribute("aria-pressed", String(active));
        }
    }

    function supportsPush() {
        return "Notification" in window && "PushManager" in window && "serviceWorker" in navigator;
    }

    function renderDevice() {
        push.hidden = ["active", "blocked", "unsupported"].includes(deviceState);
        push.disabled = busy || deviceState === "checking";
        pushStatus.textContent = {
            checking: "Kontrollerar notiser på den här enheten…",
            active: !settings?.pushEnabled
                ? "Enheten är registrerad, men pushnotiser är avstängda för kontot."
                : !settings.radarEnabled
                    ? "Enheten är registrerad, men radarbevakningen är avstängd."
                    : "Notiser är aktiverade på den här enheten.",
            inactive: "Notiser är inte aktiverade för det här kontot på den här enheten.",
            unsupported: "Den här webbläsaren stödjer inte pushnotiser.",
            blocked: "Notiser är blockerade. Ändra behörigheten i webbläsarens inställningar.",
            error: "Kunde inte kontrollera enhetsstatusen. Försök igen.",
        }[deviceState];
        push.textContent = deviceState === "error"
            ? "Kontrollera igen" : "Aktivera notiser på den här enheten";
    }

    async function checkDevice() {
        const check = ++deviceCheck;
        deviceState = "checking";
        renderDevice();
        let next;
        try {
            if (!supportsPush()) next = "unsupported";
            else if (Notification.permission === "denied") next = "blocked";
            else if (Notification.permission !== "granted") next = "inactive";
            else {
                const registration = await navigator.serviceWorker.getRegistration("/turfradar/");
                const subscription = registration && await registration.pushManager.getSubscription();
                if (!subscription) next = "inactive";
                else {
                    const { registered } = await request("/push/device-status", {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({ endpoint: subscription.endpoint }),
                    });
                    next = registered ? "active" : "inactive";
                }
            }
        } catch {
            next = "error";
        }
        if (check !== deviceCheck) return;
        deviceState = next;
        renderDevice();
    }

    async function run(message, operation) {
        if (busy) return;
        busy = true;
        status.textContent = message;
        for (const control of [...inputs, ...ranges, push, logout, retry]) control.disabled = true;
        try {
            status.textContent = await operation();
        } catch (error) {
            status.textContent = error instanceof TypeError
                ? "Kunde inte nå TurfRadar. Försök igen."
                : error.message;
        } finally {
            if (settings) render();
            panel.hidden = !settings;
            retry.hidden = Boolean(settings);
            for (const control of [...inputs, ...ranges, push, logout, retry]) control.disabled = false;
            busy = false;
            renderDevice();
        }
    }

    function load() {
        return run("Hämtar inställningar…", async () => {
            settings = await request("/settings");
            void checkDevice();
            return "Inställningarna är uppdaterade.";
        });
    }

    function save(values) {
        return run("Sparar…", async () => {
            settings = await request("/settings", {
                method: "PATCH",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(values),
            });
            return "Sparat.";
        });
    }

    function applicationKey(key) {
        const value = key.replace(/-/g, "+").replace(/_/g, "/");
        return Uint8Array.from(atob(value.padEnd(Math.ceil(value.length / 4) * 4, "=")), c => c.charCodeAt(0));
    }

    retry.addEventListener("click", load);
    for (const input of inputs) {
        input.addEventListener("change", () => save({ [input.dataset.setting]: input.checked }));
    }
    for (const button of ranges) {
        button.addEventListener("click", () => save(button.dataset.mode === "auto"
            ? { radarMode: "auto" }
            : { radiusM: Number(button.dataset.radius), radarMode: "radius" }));
    }
    push.addEventListener("click", () => {
        if (busy) return;
        if (deviceState === "error") return checkDevice();
        return run("Aktiverar notiser…", async () => {
            if (!supportsPush()) {
                throw new Error("Den här webbläsaren stödjer inte pushnotiser.");
            }
            if (await Notification.requestPermission() !== "granted") {
                void checkDevice();
                throw new Error("Notiser tilläts inte.");
            }
            await navigator.serviceWorker.register("/turfradar/service-worker.js");
            const ready = await navigator.serviceWorker.ready;
            let subscription = await ready.pushManager.getSubscription();
            if (!subscription) {
                const { publicKey } = await request("/push/public-key");
                subscription = await ready.pushManager.subscribe({
                    userVisibleOnly: true, applicationServerKey: applicationKey(publicKey),
                });
            }
            await request("/push/subscribe", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(subscription.toJSON()),
            });
            ++deviceCheck;
            deviceState = "active";
            return "Enheten är registrerad.";
        });
    });
    logout.addEventListener("click", () => run("Loggar ut…", async () => {
        await request("/auth/logout", { method: "POST" });
        try {
            localStorage.removeItem("turfradar-login-challenge");
            sessionStorage.removeItem("turfradar-map-target");
        } catch {
            // Logout on the server already succeeded.
        }
        location.replace(list);
        return "Du är utloggad.";
    }));
    window.addEventListener("pageshow", event => {
        if (event.persisted) load();
    });
    renderDevice();
    load();
})();
