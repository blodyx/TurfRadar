# TurfRadar Operations

Last updated: 2026-11-30

## Environment

- Provider: Contabo
- Ubuntu 24.04 LTS
- Docker Engine + Docker Compose
- PostgreSQL/PostGIS in Docker
- Caddy as host service
- Project: `~/TurfRadar`
- Public URL: `https://farstad.se/turfradar/`

## Normal deployment

```bash
cd ~/TurfRadar
./deploy.sh
```

`frontend/` is source; `/var/www/turfradar/` is deployed output.

For a deliberately limited API-only rebuild:

```bash
docker compose up -d --build api
```

## Safe backend checkpoint

Before restarting a changed API module:

```bash
python3 -m py_compile backend/app/api.py backend/app/admin.py
docker compose up -d --build api
docker compose logs --tail=50 api
```

Healthy output at the 2026-11-30 admin checkpoint included:

```text
Application startup complete.
Uvicorn running on http://0.0.0.0:8000
GET /api/admin/status HTTP/1.1 200 OK
```

## Useful logs

```bash
docker compose logs -f worker
docker compose logs -f location-worker
docker compose logs -f radar-worker
docker compose logs -f round-worker
docker compose logs --tail=50 api
```

## Database shell

```bash
docker compose exec db psql -U turfradar -d turfradar
```

### Taken zones by region

```sql
SELECT
    u.turf_name,
    z.region_name,
    COUNT(utz.zone_id) AS zoner
FROM users u
JOIN user_taken_zones utz ON utz.user_id = u.id
JOIN zones z ON z.id = utz.zone_id
WHERE u.turf_name = 'blodyx'
GROUP BY u.turf_name, z.region_name
ORDER BY z.region_name;
```

Checkpoint result:

- Norrbotten: 258
- Västerbotten: 1 248
- Västernorrland: 244

### Region/country counts

Use `user_taken_regions` and `user_taken_countries` keyed by local `user_id`. At checkpoint, `blodyx` has 3 regions and 1 country.

## Untaken import troubleshooting

Do not increase geographic tolerance blindly.

If preview reports unresolved zones:

1. Verify the names exist in `zones` within the selected region.
2. Remember current importer tries exact name+region first.
3. Geographic fallback remains 8 m.
4. Keep import blocked until all submitted untaken zones resolve.

This behavior was validated with Västernorrland, which moved from 1 374/1 379 to 100% matching after exact name+region became the primary match.

## Admin troubleshooting

`/api/admin/status` is now registered from `backend/app/admin.py`. If admin fails after changes:

1. `python3 -m py_compile backend/app/api.py backend/app/admin.py`
2. `docker compose logs --tail=50 api`
3. Check for `GET /api/admin/status ... 200 OK`.

Admin query aggregates for push/player/zones/regions/countries must remain separated to avoid multiplicative joins.

## PWA / Web Push

Installed iPhone PWA has been verified to receive Web Push while closed. Avoid tests that can notify all beta users. `radar_enabled` is currently the practical user control for stopping radar notifications.

## Secrets

- Keep `.env` out of Git.
- Keep `secrets/` out of Git.
- Never expose VAPID private key.
- Public VAPID key may be returned by the API.
- Avoid printing full push endpoints/keys in routine diagnostics.

## Backup - high priority

Docker volume persistence is not an off-host backup. Still required:

- Nightly `pg_dump`.
- Off-VPS copy.
- Retention such as 7 daily + 4 weekly + 6 monthly.
- Encryption where backup contains user/location/push data.
- Tested restore into temporary database/container.
- Secure recovery copy of VAPID/.env secrets.

A backup is not complete until restore has been tested.
