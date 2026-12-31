# Local monitoring and gateway

The normal installation stays at 19 services. Both add-ons are opt-in and use project-specific Docker volumes. Run these commands from the repository root.

| Command | Services on a stopped installation |
|---|---:|
| `./start.sh` | 19 |
| `./start.sh --monitoring` | 20 |
| `./start.sh --edge` | 21 |
| `./start.sh --monitoring --edge` | 22 |
| `./start.sh --mail --monitoring --edge` | 25 |

Start is additive. To switch back to core only use `./restart.sh`. To keep add-ons during restart, specify their flags again. Restart interrupts the running stack. The normal `./status.sh`, `./monitor.sh --no-stream` and `./stop.sh` include enabled add-ons. Stop preserves data.

## Uptime Kuma

Open [System health](http://localhost:13005) from Kitchen. Sign in as `arivien` with the private password in `.local/kuma-password`. The pinned [Kuma 2.5.14](https://github.com/louislam/uptime-kuma) image uses SQLite in the kuma-data volume. Keep this file in sync if you change your login. Provisioning uses the bundled Socket.IO client and assumes a local password account without MFA. Review the client before upgrading Kuma.

The first start creates nine monitors. Later runs skip existing names to preserve edits and notification settings. Keep the managed names unchanged. When Kuma runs alongside Edge, a tenth check probes Kitchen through the proxy. This check pauses automatically on a monitoring-only restart.

| Target | Probe |
|---|---|
| Kitchen | orders:8040/health |
| Activepieces | activepieces/api/v1/flags |
| Chatwoot | cw-rails:3000/health |
| Twenty | tw-server:3000/healthz |
| InvenTree | proxy/api/ with the local inventory Host header |
| Invoice Ninja | in-web/health |
| Metabase | metabase:3000/api/health |
| Warehouse connection | analytics-sync:8050/health |
| Sync and reconciliation | analytics-sync:8050/status requires six successful sources, last sync ok and last reconciliation match |
| Edge kitchen | edge-proxy:8080/health |

Checks run every 60 seconds with a 10-second timeout and three retries at 30-second intervals. Reconciliation may take five minutes to settle. A pending or stale result needs investigation in Kitchen Analytics. The status check evaluates the latest reported values and does not detect every stalled job. HTTP availability cannot guarantee successful transactions.

Notifications are off by default. Configure a private notification destination in Kuma and assign it to monitors if desired. No Discord credentials are copied. A monitor on this laptop cannot alert during a complete laptop outage.

## Aarambh Edge

The [pinned source](https://github.com/AarambhDevHub/aarambh-edge/tree/3e47b3f3f899d83d7217b23462f973f27c70c89c) builds in Docker with two Cargo jobs before core startup. Git, tar, Docker build support and internet access are needed. Allow several minutes and extra disk space on first use. Host Rust is unnecessary. Both processes share one local image. Only the two gateway binaries are built. No sample applications are started.

- [Kitchen via Edge](http://localhost:18080) and [Analytics via Edge](http://localhost:18080/analytics) share a single frontend route to orders:8040. Edge applies rate limiting, a 60-second timeout and upstream health checks. Route retries are disabled. After an interruption, check the order before resubmitting.
- [Edge admin](http://localhost:19000/admin) uses `admin@aarambh.dev` and `.local/edge-password`. The upstream teaching accounts share this password. Registry edits persist in edge-data. Keep the kitchen backend set to orders:8040.
- The original [Kitchen](http://localhost:18040) remains available. The five operational apps and standalone Metabase keep their own URLs and authentication. The Kitchen shell remains unauthenticated on both ports. No SSO or production access control is implied.

Use only synthetic data on a trusted local machine. Ports bind to loopback. Kuma joins the application networks for HTTP checks without a Docker socket. Protect the local files and volumes. Do not publish these ports.

## Resource limits and verification

Kuma has a 320 MiB container limit and a 192 MiB Node heap limit. Control has 256 MiB and proxy 96 MiB, each with one configured worker thread. Each add-on is capped at half a CPU with bounded logs. The combined 672 MiB memory ceiling excludes build overhead, swap and core services. Start with monitoring alone on low-memory hosts.

After startup, run `python3 qa/optional.py --monitoring --edge` with the enabled flags. Use `.local/env/bin/python` if necessary. This checks dashboard access, routing and rejected requests. Inspect Kuma for individual heartbeat results. When changing the Edge build recipe, rebuild the local image before testing. Keep the source revision and image tag synchronized.
