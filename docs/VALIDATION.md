# Release validation · 31 December 2026

> Historical evidence for the pre-analytics stack. See [current analytics checks](ANALYTICS_REPORT.md) for the 19-service configuration.

**PASS — 500 of 500 live scenarios.** [Generated test summary](REPORT.md) · [Reproduction steps](TESTING.md)

## Component checks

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

The suite resumed from 200 saved passes after a requested stop. The eight in-flight orders were checked before resumption. All 500 unique customer scenarios passed without duplicate invoices, payments or opportunities. Stage totals were 5 smoke, 20 integration, 50 baseline, 100 moderate and 325 full.

### Cross-application results

| System | Evidence |
|---|---|
| Order service | 485 QA orders plus 3 original samples. Of the QA orders, 345 were delivered, 100 cancelled and 40 unavailable. Fifteen invalid submissions created no order. |
| InvenTree | All 25 stock balances matched the ledger. No negative stock or outstanding reservations. |
| Invoice Ninja | 388 QA invoices, including 43 cancellations, and 345 QA payments. No balance or total mismatches. |
| Twenty CRM | 485 QA opportunities with matching stages and amounts. |
| Chatwoot | 485 QA conversations verified, including 30 private manager review notes. |
| Activepieces | 2,771 of 2,779 workflow runs succeeded. Eight failed during deliberate stock and billing outages. The corresponding recovery scenarios passed. |

Reconciliation found zero issues. All 20 benchmark combinations completed with zero unexpected request errors. The benchmark covered reads and invalid submissions at up to 50 concurrent requests. It does not establish capacity for 500 simultaneous purchases.

### Restart and persistence

The release test checked 19 services with optional mail capture and 16 in core mode. All three Mailpit interfaces returned HTTP 200. Restart and stop/start checks preserved 488 orders, 346 paid orders totalling ₹121,870 including the demo payment, and all 25 stock balances.

An escaping error prevented a second cross-application summary from printing after the last start. The startup API assertions and comparisons of the order board, stock and sample records passed. The test stack was stopped after validation.
