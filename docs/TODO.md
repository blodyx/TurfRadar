# TODO – importvägar

## Importera Turf-användarexport (`.json.gz`)

**Status:** Utvärderad, men ingen direktimport finns ännu. Exporten lämpar sig väl för att importera zonhistorik, men är inte en fullständig konto- eller inloggningsmigrering.

### Exportens innehåll och struktur

Roten är en JSON-lista med nio objekt. Varje objekt har ett avsnittsnamn och en lista med poster. I det undersökta exemplaret fanns:

| Avsnitt | Antal poster | Fält per post |
| --- | ---: | --- |
| `User Info` | 1 | `name`, `email`, `latest_location_latitude`, `latest_location_longitude`, `distance`, `count_takeover`, `count_start`, `ip`, `rounds_participated`, `regionid`, `areaid`, `date_created`, `date_supporter` |
| `Chat` | 2 | `message`, `date`, `scope`, `country`, `regionId` |
| `Device Info` | 20 | `version`, `headers` |
| `In App Purchase Receipts` | 11 | `recepit_date`, `receipt` |
| `Takeovers` | 51 802 | `zoneid`, `date` |
| `Takeovers in events` | 721 | `zoneid`, `date` |
| `Medals` | 36 | `medalid`, `date`, `medalname` |
| `Zone suggestions` | 60 | `name`, `vertexes`, `lat`, `lng`, `date` |
| `Messages to User from server` | 10 | `date`, `title`, `message` |

Fältvärdena i exporten är strängar, även ID:n, koordinater och räknare. `Chat.country` var `null`. Avsnitten `Takeovers` och `Takeovers in events` innehåller zon-ID och tidpunkt; i exemplaret täckte vanliga övertaganden 2 289 unika zoner, från 2012-09-22 till 2026-11-30.

### Möjlig import och öppna frågor

- Läs `.json.gz` och validera struktur, datum och zon-ID innan import.
- Knyt datat till den inloggade TurfRadar-användaren. Exporten innehåller inte Turf-användar-ID eller inloggningsuppgifter; namn/e-post i filen ska inte ensamma användas för att identifiera eller auktorisera ett konto.
- Mappa `Takeovers.zoneid` mot `zones.id`. Gruppera per zon för första/senaste övertagande och antal; redovisa zon-ID:n som inte kan matchas.
- Härled regioner och länder från matchade zoner. Bevara befintliga observerade och manuella poster.
- **Verifierad regel:** en turfare som tas under ett event räknas inte som UT. Turf exponerar eventdata separat via `/event{id}`, så eventdata och vanliga övertaganden hämtas från skilda API-vägar och blandas inte ihop av misstag.
- Exportens `Takeovers in events` innehåller bara `zoneid` och `date`, inte vilken turfare som togs. Den kan därför skilja ut eventtagningar, men räcker inte ensam för att koppla dem till en motspelare eller korrigera per-turfare-summor. Om sådan korrigering behövs, hämta och matcha eventdata via den separata eventvägen.
- Importera bara data som behövs. Exporten innehåller känsliga uppgifter, bland annat e-post, IP-adress, senaste position, chatt, enhetsuppgifter och köpbevis. Undvik att lagra eller logga hela filen.
- Gör importen idempotent och visa antal importerade, redan befintliga och omatchade poster innan/efter import.

## Övriga importvägar – status och begränsningar

- **Turfa – Turfer vs Turfer:** Den befintliga importen bygger på att användaren klistrar in tabellsidor. Den parsar turfarens namn, antal takes och första take. Det är en separat spelarhistorik, inte en import av zonernas övertagandehistorik.
- **Lundkvist – komplett zonhistorik:** Den aktiva importen hämtar en HTML-lista utifrån Turf-namn och matchar zonernas namn mot TurfRadars zondata. Den har verifierats för blodyx (2 289 zoner), men är beroende av en extern tjänst och dess HTML-format. Anta inte att den fungerar eller har komplett data för alla användare; visa fel och omatchade zoner och behåll en alternativ importväg.
- **Äldre zonimport – borttagen från UI:** Tidigare flöden med bookmarklet, filuppladdning och inklistring av MapConfig har plockats bort. Dokumentera dem som historiska alternativ, men återinför dem inte utan att först verifiera vilka format och användningsfall som fortfarande fungerar.
- **Otagna zoner per region:** Det separata flödet för att skicka in zonpunkter och härleda vilka zoner som redan är tagna är inte en fullständig kontohistorikimport. Håll det åtskilt från import av Turf-exporten.