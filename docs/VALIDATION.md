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

Release pending. Run the full checklist in TESTING.md before publishing. The 500 offline checks do not count as the live integration suite.
