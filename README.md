# TurfRadar

TurfRadar is a mobile-first web app and installable PWA for Turf players. It keeps a local view of the Turf world, finds relevant zones around a player's recent position, and can send Web Push notifications.

## What it does

- Syncs zones, takeovers, rounds, user profiles and locations from Turf API v6.
- Uses PostgreSQL/PostGIS for zone and proximity data.
- Provides a FastAPI backend with email magic-link sign-in and user-scoped APIs.
- Offers radar modes for nearby opportunities, including experimental Auto mode.
- Tracks player and geographic history, supports history imports, and collects assists prospectively.
- Identifies first-time-takeover (FTT) and untaken-zone opportunities.
- Supports an admin view and an installable PWA with Web Push.

Push preferences and some other database-backed features require their corresponding SQL migrations to be applied before deploying the code.

## Repository layout

```text
backend/   FastAPI application and background workers
database/  SQL schema migrations
docs/      Architecture, API, status and operations documentation
frontend/  PWA source files
compose.yaml
deploy.sh
```

## Deployment

The production deployment process and operational commands are documented in [docs/OPERATIONS.md](docs/OPERATIONS.md). On the configured server, the normal deployment entry point is:

```bash
./deploy.sh
```

Review and apply any required database migrations separately before deploying code that depends on them. Do not commit `.env` or files in `secrets/`.

## Documentation

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) - system architecture and design decisions
- [docs/API.md](docs/API.md) - Turf v6 and TurfRadar API notes
- [docs/OPERATIONS.md](docs/OPERATIONS.md) - deployment, operations and troubleshooting
- [docs/STATUS.md](docs/STATUS.md) - project status and follow-up work
