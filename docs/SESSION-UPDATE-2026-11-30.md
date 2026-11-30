# TurfRadar - Session update 2026-11-30

## Summary

This checkpoint closes a sequence of history/import and admin work with live verification.

### Taken geography

TurfRadar now tracks historical taken zones, regions and countries in addition to taken-player history. For `blodyx`, regional Turfa imports produced:

- Västerbotten: 1 248 taken zones
- Norrbotten: 258
- Västernorrland: 244
- Total: 1 750 zones, 3 regions, 1 country

### Import matching change

Untaken-zone matching previously depended on an 8 m geographic match. Västernorrland exposed five failures even though the exact zone names existed in TurfRadar.

Current rule:

1. Exact zone name in selected region.
2. 8 m geographic fallback.
3. Stop import if anything remains unresolved.

Västernorrland then reached 100% matching.

### Admin refactor

Admin was extracted from the large `api.py` into `backend/app/admin.py`. The user aggregates are calculated separately to avoid multiplicative joins. The live API rebuilt cleanly, Uvicorn started, and `/api/admin/status` returned HTTP 200.

Admin now displays per user:

- taken-player history
- taken zones
- regions
- countries
- push subscriptions

### Live checkpoint

- Database: 80 MB
- Zones: 157 550
- Owned zones: 32 996
- Users: 10
- Visible unique players: 301
- FTT candidates: 27
- Total `user_taken_zones`: 1 808

### Next focus

Auto radar remains the most important functional area to understand and improve. In parallel, the Turfa geography import should become easier for ordinary users. Avoid broad refactoring of the working beta; extract more API areas when a concrete feature change warrants it.
