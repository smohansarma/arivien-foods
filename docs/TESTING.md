# Reproducing the tests

Keep the QA stack local and idle while tests run. The harness creates real records in these demo databases. Use a clean installation per full validation. Do not replace or delete existing volumes to run tests.

## Release checklist

1. From a fresh Git checkout, run ./start.sh. Confirm all five APIs pass and ./status.sh shows 19 core services (22 with optional mail). Check Kitchen Analytics for six successful sources, five dashboards and a matching reconciliation after sync. Verify the login details locally. Startup uses the current directory's ignored .local files and project-scoped volumes.
2. Run ./test.sh to generate 500 fixtures, capture initial stock, replenish the ingredients and run five smoke cases.
3. Run ./test.sh all. The runner resumes existing IDs. Recovery cases temporarily pause the **arivien-foods** Twenty, InvenTree and Invoice Ninja containers. If interrupted, inspect docker compose ps and unpause only affected services before resuming. Retry failures using ./test.sh retry-failed after reviewing source records.
4. Review qa/REPORT.md, test_results.csv, performance_metrics.csv, integration_validation.json and concurrency_results.csv. Check every failure, including those during simulated outages. The load benchmark measures reads and invalid requests. It does not establish capacity for simultaneous paid orders.
5. Run ./restart.sh --mail. Verify three Mailpit services, the original order count and unchanged payment and stock values. Check the CRM link, payment, thread and rating for a delivered order. Run ./restart.sh to return to core mode.
6. Run ./stop.sh. Confirm all services have stopped, then ./start.sh to verify the persisted installation.

## Expected dataset

| Scenario | Inputs |
|---|---:|
| Standard deliveries | 300 |
| Cancellation before confirmation | 50 |
| Cancellation after confirmation | 40 |
| Inventory shortages | 40 |
| Invalid requests and transitions | 30 |
| Duplicate handling | 20 |
| Dependency outages and recovery | 20 |

Fifteen invalid requests should never create orders. The remaining 485 include 345 delivered, 100 cancelled and 40 unavailable. Check for duplicate invoices, payments and opportunities, any remaining holds, stock variance and missing Chatwoot updates. API limits, SQLite lock contention and interrupted in-memory queues can still affect a run.

## Offline checks

Run `python3 qa/check_checkout.py` from a Git checkout with requests and Compose installed. It uses the Git index, generates temporary configuration twice and exercises 500 simulated scenarios. It does not start containers or prove live integration. For the earlier live run see [Validation](VALIDATION.md). For the separate analytics checks see [Analytics report](ANALYTICS_REPORT.md).

With requests installed, run python3 qa/check_checkout.py from a Git checkout. This exports the Git index to a temporary directory, validates both Compose profiles and runs state-machine checks using simulated external APIs. It does not validate live integrations or reproduce outages.
