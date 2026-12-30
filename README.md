# Arivien Foods

A local cash-on-delivery demo. The kitchen dashboard opens a Chatwoot conversation and sends an event to Activepieces. Its HTTP action calls the order service, which persists state in SQLite, checks InvenTree, creates an Invoice Ninja bill and updates Twenty CRM.

**Private testing preview.** Fresh startup passed. The [validation checkpoint](docs/VALIDATION.md) covers 200 of 500 live scenarios.

## Start on Linux

Use Docker Engine with Docker Compose v2.30 or later, Bash, flock, Python 3.10+ with venv, and an internet connection for the initial downloads. Allow roughly 8 GiB of available memory and time for database migrations, static asset preparation and connector downloads. On a busy laptop, allow 30 minutes or longer for first launch. The scripts use installed Python requests or install it in a local virtual environment. Run from the repository root as your normal Docker-enabled user.

```bash
git clone https://github.com/smohansarma/arivien-foods.git
cd arivien-foods
./start.sh
```

The script generates credentials, prepares databases, configures the apps and checks their APIs. The first installation seeds 10 recipes, 25 stock items, three suppliers and three synthetic orders (delivered, unavailable and cancelled). Restarting keeps your data. This is a local demo with privileged accounts, synthetic records and an unauthenticated dashboard. Never publish the ports, expose the webhooks publicly or use real customer data.

| Application | Local address | User | File in .local/ |
|---|---|---|---|
| Kitchen | http://localhost:18040 | none | — |
| Activepieces | http://localhost:18096 | operator@arivien.test | ap-password |
| Chatwoot | http://localhost:13001 | operator@example.test | chat-password |
| Twenty | http://localhost:13000 | operator@example.test | twenty-password |
| InvenTree | http://127.0.0.1:13003 | foodadmin | inventory-password |
| Invoice Ninja | http://localhost:13002 | admin@example.test | invoice-password |

Use a separate browser profile if another installation runs on localhost. Keep the private .local directory and Docker volumes together. Losing either may prevent recovery. This stack uses Compose project arivien-foods. Only run one copy per Docker host. If the default subnet overlaps your network, set ARIVIEN_NET to an unused private /24 prefix (three octets) before first launch and keep it consistent.

## Walkthrough

1. Check rice, oil and spices on the kitchen dashboard. Select one Spiced rice and zero other items. Use synthetic details and choose Send order to Chatwoot. The ₹130 total includes ₹30 delivery.
2. Copy the generated FOOD- reference. Open the thread, inspect Activepieces Runs and find the opportunity in Twenty. Wait for Review.
3. Confirm to reserve ingredients locally and create an invoice. Check the outstanding amount in Invoice Ninja. Cancel before preparation to release the reservation and cancel any invoice.
4. Prepare consumes stock. Check the 200 g rice deduction in InvenTree. Select Ready, Dispatch, Collect cash and Deliver, waiting for each update.
5. Rate the meal. Check the Chatwoot updates, paid invoice and Customer stage. Ratings of 1 or 2 add a private manager note.

Cash and courier assignment are simulated. Activepieces uses an in-memory queue. If interrupted, compare payment, invoice and stock history before retrying. A timeout can occur after an external write.

## Commands

See [testing and release checks](docs/TESTING.md) for test scope and recovery.

- ./status.sh and ./monitor.sh show this project only. Add --no-stream to monitor for a snapshot.
- ./stop.sh and ./restart.sh retain volumes. Automatic restart is off.
- ./start.sh --mail includes Mailpit on ports 18025, 18026 and 18027 for Twenty, Chatwoot and Invoice Ninja. Use ./restart.sh to return to core services.
- ./seed.sh generates synthetic test inputs locally. It does not submit orders.
- python3 qa/offline.py after seeding checks the state machine with simulated integrations.
- ./test.sh runs five live smoke cases. ./test.sh all runs all stages, reconciliation and a concurrency benchmark. Use a dedicated test installation. The suite adds stock, creates orders, invoices and payments and deliberately pauses this project's services during recovery checks. Do not use the dashboard during a run. Keep qa/ outputs for resumption. Results are local to this installation.
- bash manage.sh component NAME runs a setup step for troubleshooting (twenty, inventory, chat, invoice or automation).

The applications run from upstream images under their respective licenses. No existing deployment data is bundled.
