# Validation checkpoint

This records component tests on a Linux laptop. The first-run tests used isolated Docker volumes, credentials, network ranges and ports. The original deployment remained online. No data or integration keys from the original deployment were imported.

| Check | Observed |
|---|---|
| Temporary Git checkout | Shell syntax, 16 core services, 19 with mail, persistent generated configuration and isolated mounts passed |
| Offline scenario checks | 345 delivered, 100 cancelled, 40 unavailable and 15 rejected using simulated integrations |
| Twenty | Fresh database, user, workspace, activation, key provisioning and repeat API read passed |
| Chatwoot | Prepared database, created operator and demo inbox |
| Invoice Ninja | New database, HTTP health check and login API returned success |
| InvenTree | Direct migration and static collection succeeded. Seeded 10 recipes and 25 stock lines |
| Activepieces | Catalog wait, flow publication, repeat lookup and synthetic callback to the order service succeeded |
| Operations | Monitor snapshot, status and stop checked on the isolated stack |

The callback used a synthetic unrecognized event and did not create a customer order. An earlier updater was stopped during plugin collection. The replacement uses the packages already in the InvenTree image. On initial catalog sync Activepieces returned a transient 404, so setup now waits for both connectors.

## Combined release test

A clean checkout at 91f2b52 started successfully using ./start.sh with the release isolation flag. All 16 core containers ran together and the kitchen created delivered, unavailable and cancelled examples.

The saved live results contain 200 passes and zero recorded failures. Smoke (5), integration (20), baseline (50) and moderate (100) completed. The last stage recorded 25 additional passes before the run was stopped by request. The remaining 300 cases are unverified. Final reconciliation, concurrency benchmarks and restart, persistence and mail checks remain outstanding. See TESTING.md for the full procedure. Offline checks are separate.
