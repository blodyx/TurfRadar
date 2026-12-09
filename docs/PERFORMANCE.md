# Prestandagenomgång och arbetsplan

Datum: 2026-12-09  
Branch: `perf/app-performance`  
Granskad bas: `6bb117b80d2d651596427e7f2c85d3cb416fb14e`

## Mål och avgränsning

Snabbare laddning, mindre onödigt arbete vid uppdatering och stabilare svarstider när historik och användarantal växer. Bevara skillnaden mellan List, Radar och Explore, sessionbaserad behörighet, UT kopplat till zonägaren och Assist kopplat till spelaren.

Detta är en statisk kodgranskning, inte ett benchmark. Inga uppmätta tidsvinster eller produktionsflaskhalsar är verifierade. Ingen applikationskod, databasmigration eller driftskonfiguration ändras i denna commit. Ingen driftsättning har gjorts.

Underlag: `backend/app/api.py`, `radar_worker.py`, `takeover_worker.py`, `location_worker.py`, `frontend/app.js`, `map.js`, `service-worker.js`, `compose.yaml`, `deploy.sh`, `database/001_create_zones.sql`, `database/025_add_assist_radar.sql`, `docs/ARCHITECTURE.md`, `docs/STATUS.md`, `docs/TODO.md`, `docs/caddy-turfradar-cache.patch`, `backend/tests/test_map_explore.py` och `tests/map-mode.test.js`. Detta är inte en fullständig granskning av alla importer, adminflöden eller alla migrationsfiler. Dokumentationens historiska driftsvärden behandlas inte som aktuella produktionsmätningar.

## Prioriterad ordning

| Ordning | Åtgärd | Förväntad nytta, ännu inte uppmätt | Risk |
| --- | --- | --- | --- |
| 0 | Mät API, SQL, rendering och anropsantal | Gör det möjligt att välja rätt optimering och verifiera vinsten | Låg med avidentifierad mätning |
| 1 | Skydda radarhämtningar mot överlapp och inaktuella svar; pausa List-pollning när sidan är dold | Färre onödiga anrop och inget äldre svar som skriver över ett nyare | Låg, men inställningsändringar måste få en ny hämtning |
| 2 | Optimera Nearest och UT-frågan utifrån frågeplaner | Mindre SQL-arbete och mindre överföring till Python | Medel; bevara resultat och summeringar |
| 3 | Återanvänd kartmarkörer och sökområdeslager | Mindre DOM-/Leaflet-arbete, bevarade popuper | Medel; testa filter och lägesbyten |
| 4 | Batcha radar-workerns state-hantering och minska transaktionslängden | Färre SQL-rundresor och kortare låshållning | Medel–hög; påverkar notifieringssemantik |
| 5 | Optimera Explore om mätning visar behov | Mindre arbete i stora synliga områden | Medel; bevara kategoritak och flerkategoriträffar |
| 6 | Utvärdera anslutningspool och sessionsskrivningar | Lägre anslutningskostnad och färre onödiga skrivningar | Medel; verifiera transaktions- och poollivscykel |

## 0. Baslinje före optimering

Mät separat:

- Första laddning och återkommande uppdatering i List och Radar.
- Explore efter panorering, vid oförändrat kartområde och i ett tätt område.
- `GET /api/radar`, `GET /api/map/explore` och `GET /api/radar/assist-trail/{turf_user_id}`: total svarstid, p50, p95, SQL-tid, SQL-antal och svarsstorlek.
- Radar med Nearest på respektive av, samt med liten respektive stor användarhistorik.
- Databasanrop, rader hämtade till Python och genomloppstid per worker-varv.
- Browserns nätverksanrop, långa huvudtrådsuppgifter och antal tillagda/borttagna markörer.

Använd `EXPLAIN (ANALYZE, BUFFERS)` på läsfrågorna med representativa data i testmiljö eller återställd databas. Kommandot exekverar frågan: kör det inte obetänksamt på skrivfrågor eller i produktion. Kontrollera faktiska index och statistik innan nya index föreslås. Logga inte cookies, tokens, e-post eller exakta spelarpositioner.

## 1. Pollning och konkurrerande hämtningar

### Verifierat i koden

- `frontend/app.js:711–819`: List använder `setInterval(loadRadar, AUTO_REFRESH_MS)` med `AUTO_REFRESH_MS = 30_000`. Timern kontrollerar inte `document.hidden`. Att uppdateringsknappen är avstängd är inte ett skydd mot timer- eller inställningsutlösta parallella anrop.
- `frontend/map.js:1314–1412,1510–1516`: kartans radarhämtning har inget in-flight-/sekvensskydd. Kartans timer har däremot redan `document.hidden`-skydd och kör var `30000` ms.
- `map.js:1118–1175`: Explore har redan `AbortController` och `350` ms debounce. Återimplementera inte dessa som om de saknades.
- Karttimern hämtar hela `/api/radar` även i Explore. Det kan behövas för position och inställningar, men den fullständiga möjlighetsberäkningen är en kandidat för minskat arbete om mätning visar att den är dyr.

### Rekommendation

En samordnad hämtning per vy, svarsgenerering/sekvensnummer och definierad timeout. Pausa Lists timer när dokumentet är dolt och gör en färsk hämtning när det blir synligt. Vid inställningsändring måste en ny hämtning köas eller ersätta den gamla; en enkel `if (pending) return` kan annars tappa uppdateringen. Avbruten browser-fetch är inte en garanti för att redan påbörjad serversökning stoppas.

Behåll positionens färskhet i Explore. Ändra inte dess bakgrundshämtning till en ny endpoint utan att först mäta och utforma ett bakåtkompatibelt kontrakt.

### Verifiering

Simulera ett långsamt svar, snabba inställningsändringar, vybyte och dold/synlig flik. Kontrollera att äldre data aldrig ersätter nyare och att senaste inställningen faktiskt hämtas.

## 2. Radar-API: upprepat Nearest-arbete och sen UT-begränsning

### Verifierat i koden

- `backend/app/api.py:98–174,1217–1386`: Nearest gör fem separata anrop till `_fetch_nearest_zone` för otagen zon, FTT, ny kommun, ny region och nytt land, samt separata frågor för UT och Assist. Det blir sju Nearest-frågor när funktionen är på.
- De fem zonfrågorna använder samma `NEAREST_ZONE_QUERY`, där `taken_areas` definieras som `MATERIALIZED`. Samma användarhistorik kan därmed behandlas upprepade gånger inom samma HTTP-anrop; exakt arbete per frågeplan måste mätas.
- Befintliga Nearest-frågor använder redan `ORDER BY location <-> u.location LIMIT 1`. Föreslå inte KNN som en saknad funktion.
- `api.py:1031–1111,1466`: UT-frågan saknar `LIMIT`, hämtar alla matchande zoner och returnerar sedan `zones[:20]`. Summeringen använder `len(zones)` före kapningen.
- `api.py:354–410,456–464,973–978`: autentisering öppnar en anslutning och skriver `user_sessions.last_seen_at`; radar öppnar sedan en separat anslutning. När alla radarintressen och Nearest är på och anropet lyckas blir flödet 13 SQL-satser: 2 för sessionen, 1 för användaren, 3 för lokala kategorier och 7 för Nearest.

### Rekommendation

Mät Nearest på/av först. Pröva att dela beräkningen av tagna kommuner inom ett anrop, exempelvis i en gemensam SQL-sats med separata indexstödda deluppslag. En stor gemensam tabellskanning kan bli långsammare än befintlig KNN: jämför frågeplaner och resultat innan den väljs.

För UT: separera total/summering från de 20 detaljraderna som faktiskt skickas. Låt databasen begränsa detaljrader utan att tappa summeringen. Fältet `summary.uniquePlayers` räknar i dag zonrader, inte distinkta ägare; korrigering av den betydelsen är en separat produkt-/korrekthetsändring och får inte smygas in som prestandaoptimering. Testa flera zoner med samma ägare och avståndslikheter.

Bevara global Nearest-sökning utanför aktuell radie. Att lägga på ett radietak eller bara välja bland lokala resultat skulle förändra funktionen.

## 3. Kartan ritar om oförändrade lager

### Verifierat i koden

- `frontend/map.js:664–741`: `renderMarkers` och `renderSearchArea` börjar med `clearLayers()` och återskapar lager.
- `map.js:1021–1112`: Explore gör samma sak när resultat eller filter renderas.
- `map.js:1314–1412`: radaruppdateringen kör rendering igen även om zoner och sökområde är oförändrade.
- `markerIcon` skapar en ny `L.divIcon` per markör.

### Rekommendation

Börja med stabila ID:n för zoner och spelare och återanvänd markörer. Uppdatera bara ändrade koordinater, ikoner och popupinnehåll; ta bort försvunna träffar. Återanvänd ikoner per kategori och uppdatera sökområdet först när geometrin ändras. Positionens ålder och färskhetsberoende innehåll måste fortfarande uppdateras även om koordinaterna inte ändrats.

Ingen ny kartmotor eller klustringsdependency som första åtgärd. Mät först på mobil och med befintliga resultattak.

### Verifiering

Öppen popup ska överleva oförändrad uppdatering. Testa filter, försvunna objekt, Assist/Ghost Trail, automatisk förflyttning, manuell panorering till Explore och återgång till Radar. Radar ska fortfarande visa hela aktiva sökområdet.

## 4. Radar-worker: N+1-frågor och extern push i transaktionen

### Verifierat i koden

- `backend/app/radar_worker.py`, `scan_user`: varje användare börjar med namn-till-ID-matchning av importerad spelarhistorik mot `SELECT DISTINCT LOWER(current_owner_name), current_owner_id FROM zones`.
- UT, FTT, otagna zoner och Assist läser och uppdaterar state post för post. Flera grenar gör dessutom en separat SQL-fråga för jämförelsen med `30 minutes` cooldown.
- `main` behandlar användarna sekventiellt inom samma anslutnings-/transaktionskontext. `send_payload` anropar externa `webpush` medan denna transaktion fortfarande pågår och anger ingen explicit timeout i anropet.
- Workern väntar `30` sekunder efter avslutat varv; detta är inte en garanti för ett varv var 30:e sekund om arbetet tar tid.

### Rekommendation

Läs befintligt state i batch per användare och kategori, beräkna behörighet samlat och skriv med batch/upsert. Bevara den befintliga `30 minutes`-regeln och uppdatera inte `notified_at` före verifierad leverans.

Mät och flytta namnmatchningen till import/synk eller gemensam bearbetning om den är dyr. Bevara matchning även för namn som först blir kända efter importen.

Separera databasarbete från extern leverans med tydlig fel-/retry-semantik och explicit nätverkstimeout. Kortare transaktion per användare kan vara ett avgränsat steg, men ändrar felisolering. Flytta inte bara push efter commit: en krasch mellan state-skrivning och leverans får inte tappa notiser eller orsaka okontrollerade dubletter. En persistent outbox är ett möjligt senare alternativ om kraven motiverar det, inte ett krav för första prestandasteget.

## 5. Explore: resultattak begränsar inte allt beräkningsarbete

### Verifierat i koden

- `backend/app/api.py:1613–2081`: frågorna materialiserar kandidater, beräknar kategori-egenskaper och avstånd samt använder `ROW_NUMBER()` och `COUNT(*) OVER` före rankbegränsning.
- Sex zonkategorier har tak `80` vardera; Assist har tak `50`. API-kontraktets `maxFeatures` är därmed `530`, före deduplicering av zoner som matchar flera kategorier.
- Servern hämtar en extra rad per kategori (`cap + 1`), men frågan beräknar ändå ett fullständigt kategoriantal. Svaret lämnar bara `min(count, cap)` och `truncated`.
- Skydd finns redan för högst `5` graders spann, `250` km per dimension och `30000` km² yta. Bbox använder geography-`ST_Intersects`; `zones.location` och `visible_players.location` har GiST-index i de granskade migrationsfilerna. Faktisk indexanvändning är inte verifierad.

### Rekommendation

Undersök om fulla fönsterräkningar kan ersättas med begränsade kategoriuppslag som hämtar `cap + 1`, utan att materialisera och sortera mer än nödvändigt. Mät mot den befintliga gemensamma kandidatberäkningen: separata uppslag kan också duplicera arbete. Bevara sammanfogade egenskaper för flerkategoriträffar, samma avståndsordning, kategoritak och datalinjepassager.

Undvik samma bbox-hämtning upprepade gånger under en pågående begäran. Eventuell cache måste vara användarisolerad och ta hänsyn till inställningar, historik och positionernas färskhet. Ingen global cache av personliga resultat.

## 6. Anslutningar, skrivningar och statiska resurser

### Verifierat i koden

- API använder `psycopg.connect` direkt; den granskade huvudmodulen har ingen anslutningspool.
- `get_current_user` skriver `last_seen_at` på varje lyckad autentisering.
- `deploy.sh` skapar redan innehållsbaserade frontendversioner och versionsmärkta JS-/CSS-adresser. Caddy-patchen anger `public, max-age=31536000` för versionsmärkta JS/CSS, `no-store` för `version.json` och `no-cache` för HTML, service worker och manifest. Det är inte verifierat att patchen är applicerad i produktion.
- `frontend/service-worker.js` hanterar push och notifieringsklick, inte en fetch-/app-shell-cache.

### Rekommendation

Utvärdera en liten begränsad anslutningspool först när anslutningskostnaden har mätts. Se över frekvensen för `last_seen_at`-skrivningar utan att försvaga sessionskontroll eller förlänga sessioner av misstag.

Kontrollera riktiga HTTP-cacheheaders och komprimering i driftsmiljön innan mer frontendbyggsystem införs. Ingen slutsats om saknad gzip/Brotli kan dras från repot. Behåll versionskontroll och fungerande uppdatering av installerad PWA. Service-worker-cache är en separat förändring med risk för gamla klientversioner och är inte förstahandsåtgärden.

## Korrekthetsrisk att hålla separat

`takeover_worker.py` pollar var `60` sekund med `2` minuters överlapp. Assist-händelser har explicit deduplicering, medan `record_taken_player` och `record_taken_geography` ökar observerade räknare vid varje behandlat event utan motsvarande eventdeduplicering i de granskade funktionerna. Återspelade event kan därför ge extra skrivningar och felaktigt ökade räknare. Verifiera med återspelningstest och hantera som separat korrekthetsfix. Ta inte bort överlappet för att minska belastning: det kan försämra datainsamlingen.

## Test- och leveransplan

Gör små separata ändringar i ordningen ovan. För varje steg:

1. Spara baslinje från samma dataset och scenario.
2. Lägg till beteendetester för den förändrade logiken.
3. Kör befintliga tester och nya tester.
4. Jämför resultat, SQL-antal, svarsstorlek, p50/p95 och browserarbete före/efter.
5. Driftsätt först efter godkänd verifiering; ingen automatisk databasändring från denna plan.

Relevanta befintliga kommandon från repots testlayout, att köra i en komplett utvecklingsmiljö:

```sh
PYTHONPATH=backend python -m unittest discover -s backend/tests -p 'test_*.py'
node --test tests/*.test.js
bash deploy.sh --dry-run
```

Komplettera med integrationstester mot PostgreSQL/PostGIS och ett mobilt browser-/PWA-test. Granskade Explore-tester mockar databasanslutningen och map-mode-tester kontrollerar källkodsmönster; de verifierar inte verkliga frågeplaner eller renderingstider.

### Verifieringsstatus för denna dokumentationscommit

- Branch skapad från ovan angiven bas och relevant kod läst via GitHub.
- Inga beteendeändringar eller prestandaförbättringar har implementerats.
- Automatiska applikationstester, SQL-profiler och browserbenchmarks har inte körts. Lokal hämtning av komplett repo misslyckades på grund av saknat git och DNS-åtkomst; genomgången gjordes därför med GitHub-verktygen och lokalt extraherade kodfiler.
- Dokumentet ska följas upp med riktiga mätningar, inte användas som bevis för en viss tidsvinst.
