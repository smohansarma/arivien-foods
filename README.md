# Arivien Foods

A local cash-on-delivery demo. The kitchen dashboard opens a Chatwoot conversation and sends an event to Activepieces. Its HTTP action calls the order service, which persists state in SQLite, checks InvenTree, creates an Invoice Ninja bill and updates Twenty CRM. An isolated **Metabase OSS + PostgreSQL 16** analytics module synchronizes operational data for executive, sales, customer, inventory and operational reporting.

**Test coverage.** The [previous 16-service release](docs/VALIDATION.md) passed 500 live integration scenarios. This analytics update passed 500 offline scenarios with simulated APIs. [Live analytics checks](docs/ANALYTICS_REPORT.md) cover the six sources, signed dashboards and reconciliation separately. The full live suite was not repeated for this update.
[Integration roadmap (PDF)](docs/Integration-Roadmap.pdf) covers the current gateway and monitoring setup, a read-only demo and proposed next steps.


## Start on Linux

Anyone can clone this repository over HTTPS. No GitHub invitation or separate app downloads are needed.

### Requirements

- Linux with Git, Bash, `flock` (util-linux), Python 3.10+ and `venv`.
- Docker Engine running with Docker Compose v2.30 or later. Your normal user must be able to run `docker info`.
- Docker build support and internet access for the initial images, Python dependencies and Activepieces connectors. The scripts use an installed copy of Python `requests` or install it in a local virtual environment.
- Plan for at least 10 GiB of available RAM as a planning estimate and free local ports listed below. The release was tested on a Linux laptop. Hardware, network speed and image availability affect startup time.

### Clone and run

```bash
git clone https://github.com/smohansarma/arivien-foods.git
cd arivien-foods
./start.sh
```

Allow **30 minutes or more** on the first launch for image downloads, migrations, static files and connector setup. Later starts reuse local data. Wait for the kitchen URL to appear in the terminal.

Once startup finishes, open **[Kitchen dashboard](http://localhost:18040)**. Run `./status.sh` to check the services and `./stop.sh` when finished.

## What each installation includes

The script generates credentials, prepares databases, configures the apps and checks their APIs. The first installation seeds 10 recipes, 25 stock items, three suppliers and three synthetic orders (delivered, unavailable and cancelled). Restarting keeps your data. This is a local demo with privileged accounts, synthetic records and an unauthenticated dashboard. Never publish the ports, expose the webhooks publicly or use real customer data.

The standard setup starts **19 services** (16 operational + 3 analytics: `bi-db`, `analytics-sync`, `metabase`). It includes three examples, not the previous test database. Running the 500 scenarios is optional. Each machine gets its own passwords, API keys, stock, orders and conversations.

### Local sign-in

Read the password file for the app you need on your own machine. For example, use `cat .local/inventory-password` to retrieve the InvenTree password privately. Keep these files, terminal output and any screenshots containing secrets out of shared channels.

| Application | Local address | User | File in .local/ |
|---|---|---|---|
| Kitchen | http://localhost:18040 | none | — |
| Kitchen Analytics | http://localhost:18040/analytics | none (short-lived signed embed) | — |
| Metabase BI | http://localhost:13004 | operator@arivien.test | metabase-password |
| Activepieces | http://localhost:18096 | operator@arivien.test | ap-password |
| Chatwoot | http://localhost:13001 | operator@example.test | chat-password |
| Twenty | http://localhost:13000 | operator@example.test | twenty-password |
| InvenTree | http://127.0.0.1:13003 | foodadmin | inventory-password |
| Invoice Ninja | http://localhost:13002 | admin@example.test | invoice-password |

Use a separate browser profile if another installation runs on localhost. Keep the private .local directory and Docker volumes together. Losing either may prevent recovery. This stack uses Compose project arivien-foods. Only run one copy per Docker host. If the default subnet overlaps your network, set ARIVIEN_NET to an unused private /24 prefix (three octets) before first launch and keep it consistent.

## Where the five operational apps and Metabase come from

This repository contains the [kitchen dashboard and order service](app/), [startup logic](manage.sh), [configuration generator](configure.py), [Activepieces flow setup](flow.py) and [test suite](qa/). The five operational applications and Metabase are maintained separately. Compose builds the [sync service](analytics/) locally and runs PostgreSQL 16 for reporting and Metabase settings. You only need to clone Arivien Foods to run the demo.

When you run `./start.sh`, Docker Compose reads [compose.yaml](compose.yaml), downloads missing images from Docker Hub and GitHub Container Registry, and starts them locally. It also starts the database, cache, proxy and worker services. The scripts create local accounts, connect the APIs and publish the workflow. No credentials or databases from the original laptop are needed.

| Upstream source | Image selected in Compose | Role |
|---|---|---|
| [Activepieces](https://github.com/activepieces/activepieces) | `ghcr.io/activepieces/activepieces:0.95.0` | Receives events and calls the order service |
| [Chatwoot](https://github.com/chatwoot/chatwoot) | `chatwoot/chatwoot:v4.21.0` | Customer messages and feedback |
| [Twenty CRM](https://github.com/twentyhq/twenty) | `twentycrm/twenty:v2.75.0` | People and opportunities |
| [InvenTree](https://github.com/inventree/InvenTree) | `inventree/inventree:1.8.0` | Ingredients and stock movements |
| [Invoice Ninja](https://github.com/invoiceninja/invoiceninja) | `invoiceninja/invoiceninja-debian` pinned by SHA-256 digest in Compose | Invoices and cash payments |
| [Metabase](https://github.com/metabase/metabase) | `metabase/metabase:v0.64.15` | BI dashboards over read-only PostgreSQL warehouse |

See the [Analytics & Metabase guide](docs/ANALYTICS.md) and the [analytics implementation report](docs/ANALYTICS_REPORT.md) for schema, sync pipeline, dashboard usage, security controls and limitations.

To change the order workflow, start with [app/app.py](app/app.py). To change an upstream application itself, build a custom image from its source and update the corresponding services in Compose. The standard installation uses the published Activepieces image.

### How the apps work together

```mermaid
flowchart TD
  D[Kitchen dashboard] -->|Submit order or action| O[Order service]
  O <-->|Order state| S[(SQLite)]
  O -->|Order event| A[Activepieces]
  A -->|HTTP callback| O
  O <-->|Conversation and feedback| C[Chatwoot]
  O -->|Contact and opportunity| T[Twenty CRM]
  O <-->|Check and deduct ingredients| I[InvenTree]
  O <-->|Invoice and payment| N[Invoice Ninja]
  O & A & C & T & I & N -.-> X[Analytics sync]
  X --> W[(PostgreSQL 16 warehouse)]
  W -->|Read only| M[Metabase]
  M -->|Signed dashboards| D
```

The dashboard starts the order. The service creates a Chatwoot thread and sends an event to Activepieces. The callback processes the pending action once. The kitchen operator advances the order through preparation and delivery. The service posts updates to the same conversation.

### Analytics

Open [Kitchen Analytics](http://localhost:18040/analytics) to view five dashboards with 42 cards. Check the six source indicators and reconciliation status. Sync runs about every 30 seconds and reconciliation about every five minutes. Manual **Sync now** refreshes the warehouse. **Sync CRM** on an order updates Twenty separately.

![Kitchen analytics with synthetic orders](docs/screenshots/analytics-integrated.png)

Enter a synthetic name and a unique demo phone for each new customer. Reused phone numbers can share a Chatwoot contact or Twenty person. [Customer matching](docs/ANALYTICS.md#customer-identity) flags these cases without rewriting history. Hashed keys are pseudonymous and display names remain visible. Anyone with local kitchen access can request a signed embed.

## Walkthrough

1. Check rice, oil and spices on the kitchen dashboard. Select one Spiced rice and zero other items. Use synthetic details and choose Send order to Chatwoot. The ₹130 total includes ₹30 delivery.
2. Copy the generated FOOD- reference. Open the thread, inspect Activepieces Runs and find the opportunity in Twenty. Wait for Review.
3. Confirm to reserve ingredients locally and create an invoice. Check the outstanding amount in Invoice Ninja. Cancel before preparation to release the reservation and cancel any invoice.
4. Prepare consumes stock. Check the 200 g rice deduction in InvenTree. Select Ready, Dispatch, Collect cash and Deliver, waiting for each update.
5. Rate the meal. Check the Chatwoot updates, paid invoice and Customer stage. Ratings of 1 or 2 add a private manager note.

Cash and courier assignment are simulated. Activepieces uses an in-memory queue. If interrupted, compare payment, invoice and stock history before retrying. A timeout can occur after an external write.

## Commands

Run commands from the cloned directory.

| Command | What it does |
|---|---|
| `./start.sh` | Prepare and start the core services. Run again after a reboot. |
| `./status.sh` | Show container state, health checks and ports. |
| `./monitor.sh` | Watch CPU and memory. Use Ctrl+C to exit or add `--no-stream` for a snapshot. |
| `./stop.sh` | Stop this stack, including mail capture, and keep its volumes. |
| `./restart.sh` | Restart in core mode. Automatic restart is disabled. |
| `./start.sh --mail` or `./restart.sh --mail` | Include all three Mailpit inboxes, bringing the total to 22 services. |

For password reset or email testing, enable mail capture before requesting a message. Open [Twenty mail](http://localhost:18025), [Chatwoot mail](http://localhost:18026) or [Invoice Ninja mail](http://localhost:18027). Use `./restart.sh` to switch back to core mode.

### Optional system health and gateway

Run `./start.sh --monitoring --edge` to include [Uptime Kuma](http://localhost:13005), [Kitchen via Aarambh Edge](http://localhost:18080) and [Edge admin](http://localhost:19000/admin). The two flags work independently. A stopped stack starts with 20 services for monitoring, 21 for Edge, 22 for both, or 25 including mail. Edge builds from pinned Rust source inside Docker on first use. The original Kitchen URL remains available.

See [setup, credentials, resource limits and checks](docs/OPTIONAL.md). These local demo services do not provide production access control. Use `./restart.sh` without flags to return to core services only.

## Testing and results

**Use a dedicated test installation.** The live suite creates orders, changes stock, records simulated payments and deliberately pauses services during recovery tests. Avoid manual orders while it runs. For the same baseline as the reported run, test immediately after initial startup, before the walkthrough.

| Command | What it tests |
|---|---|
| `./seed.sh` | Generate 500 synthetic input cases locally without submitting orders. |
| `python3 qa/offline.py` | After seeding, check order logic with simulated APIs. Use `.local/env/bin/python` if startup installed requests there. |
| `./test.sh` | Run five live smoke cases against the running stack. |
| `./test.sh all` | Run all stages, reconcile records and benchmark selected requests. Saved passing cases are skipped on resume. |
| `./test.sh retry-failed` | Retry failed scenarios after reviewing the source records. |

### Previous live release run · 16 operational services · 31 December 2026

| Scenario | Passed |
|---|---:|
| Standard deliveries | 300/300 |
| Cancellation before confirmation | 50/50 |
| Cancellation after confirmation | 40/40 |
| Inventory shortage | 40/40 |
| Invalid requests and transitions | 30/30 |
| Duplicate handling | 20/20 |
| Integration failure and recovery | 20/20 |
| **Total** | **500/500** |

- Fifteen invalid submissions created no orders. The other 485 cases plus three starter orders produced 488 stored orders. Restart checks preserved the orders, payment totals and inventory.
- All 25 stock balances matched. Reconciliation found zero issues. Eight of 2,779 Activepieces runs failed during deliberate outages. The corresponding recovery tests passed.
- All 20 benchmark combinations passed with zero unexpected request errors. These measured reads and invalid submissions at up to 50 concurrent requests. They do not establish capacity for 500 simultaneous purchases.

See the [saved report](docs/REPORT.md), [validation details and limitations](docs/VALIDATION.md) and [reproduction checklist](docs/TESTING.md). Your own results appear under `qa/` in `test_results.csv`, `performance_metrics.csv`, `integration_validation.json`, `concurrency_results.csv` and `REPORT.md`. Keep the generated files if resuming a run.

## Troubleshooting

| Symptom | What to check |
|---|---|
| Docker fails before startup | Check `docker info`, `docker compose version`, Python and available RAM. |
| A port is already allocated | Check `docker ps` and the local addresses above. Avoid running two copies on the same host. |
| First startup seems slow | In another terminal, run `./status.sh`. Inspect a service with `docker compose logs --tail=50 tw-server` or substitute `stock`, `cw-rails`, `in-app` or `activepieces`. Keep logs private. |
| Activepieces is waiting for connectors | Allow the catalog to sync. Check internet access before retrying `./start.sh`. |
| Another command is running | Wait for the active setup or test command. Avoid starting a second copy. |
| A setup step failed | After fixing the cause, run `./start.sh` again. For individual setup steps use `bash manage.sh component NAME` with `twenty`, `inventory`, `chat`, `invoice` or `automation`. |
| An order timed out | Match the order ID in Activepieces, Invoice Ninja, InvenTree and Twenty before retrying. Check for a recorded payment first. |

The repository is public. The running dashboard is intended for local demos only. Keep ports bound to loopback, protect `.local/` and avoid sharing database backups. Removing Docker volumes deletes persistent application data.

The applications run from upstream images under their respective licenses. No existing deployment data is bundled.
