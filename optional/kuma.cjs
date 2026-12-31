// Run inside the pinned Kuma image using its own Socket.IO client.
// The local account password comes from stdin, never argv or the monitor URLs.
const { io } = require("socket.io-client");
const password = require("fs").readFileSync(0, "utf8").trim();
const username = "arivien";
const edge = process.argv[2] === "1";
const definitions = [
  ["Kitchen", "orders:8040/health"],
  ["Activepieces", "activepieces/api/v1/flags"],
  ["Chatwoot", "cw-rails:3000/health"],
  ["Twenty", "tw-server:3000/healthz", "localhost:13000"],
  ["InvenTree", "proxy/api/", "127.0.0.1:13003"],
  ["Invoice Ninja", "in-web/health", "localhost:13002"],
  ["Metabase", "metabase:3000/api/health"],
  ["Warehouse connection", "analytics-sync:8050/health"],
  ["Sync and reconciliation", "analytics-sync:8050/status"],
  ["Edge kitchen", "edge-proxy:8080/health"],
];
const socket = io("http://127.0.0.1:3001", {reconnection: false, transports: ["websocket"]});
const call = async (event, ...args) => {
  const result = await socket.timeout(20000).emitWithAck(event, ...args);
  if (event !== "needSetup" && !result?.ok) throw new Error(event + " failed");
  return result;
};

async function provision() {
  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error("Kuma login unavailable")), 15000);
    socket.once("loginRequired", () => { clearTimeout(timer); resolve(); });
  });
  if (!password) throw new Error("Missing .local/kuma-password");
  if (await call("needSetup")) await call("setup", username, password);
  await call("login", {username, password});
  let monitors;
  socket.on("monitorList", list => { monitors = Object.values(list); });
  await call("getMonitorList");
  if (!monitors) throw new Error("Missing monitor list");
  let added = 0;
  for (const [label, target, host] of definitions) {
    const name = "Arivien · " + label;
    const url = "http://" + target;
    const existing = monitors.find(m => m.name === name);
    const gateway = label === "Edge kitchen";
    if (existing) {
      // Only the profile-managed gateway check follows the selected profiles.
      if (gateway && existing.url === url && Boolean(existing.active) !== edge)
        await call(edge ? "resumeMonitor" : "pauseMonitor", existing.id);
      continue;
    }
    if (gateway && !edge) continue;
    const check = {
      name, url, type:"http", method:"GET", interval:60, retryInterval:30,
      maxretries:3, timeout:10, maxredirects:0, accepted_statuscodes:["200-299"],
      notificationIDList:{}, conditions:[], headers:host ? JSON.stringify({Host:host}) : null
    };
    if (target.endsWith("/status")) Object.assign(check, {
      type:"json-query", jsonPathOperator:"==", expectedValue:"true",
      jsonPath:'last_sync.status = "ok" and last_reconcile.status = "match" and $count(sources[status="ok"]) = 6'
    });
    await call("add", check);
    added++;
  }
  console.log("Kuma checks added:", added);
}
provision().catch(err => {
  console.error("Kuma setup:", err.message, "Check the local account and monitor settings.");
  process.exitCode = 1;
}).finally(() => socket.disconnect());
