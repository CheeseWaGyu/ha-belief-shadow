// Belief Shadow (phantom) — Node consumer shim.
//
// Role: the only Varco-JIT consumer in the add-on. It subscribes to the FP2
// Presence Sensors (read/subscribe/history only, manifest actions empty),
// forwards observations to the Python inference process, answers history
// backfill requests, and signs + forwards belief updates to the companion
// integration. It never operates Home Assistant: there is no code path here
// that invokes a service, and the grant it requests carries no actions, so
// the Authority would refuse one anyway (see ../../vendor/VENDOR.md).
//
// Protocol with the Python process (JSON Lines):
//   stdout (shim -> Python), one JSON object per line, nothing else:
//     {"type":"status","status":"unconfigured|awaiting_approval|connected|
//        disconnected|error","subscription_state":<same value>,
//        "consumer_public_key":<b64url|null>,"mock":<bool>,
//        "detail":<string|null>,"pairing_code":<string|null>,
//        "request_id":<string|null>,"received_utc":<iso>}
//     {"type":"observation","source":"snapshot|subscribe",
//        "entity_id":<str>,"state":<str>,"attributes":{},
//        "last_changed":<iso|null>,"received_utc":<iso>}
//     {"type":"history","entity_id":<str>,
//        "points":[{"t":..,"state":..,"v":..}, ...],
//        "start_utc":<iso|null>,"end_utc":<iso|null>,
//        "error":<string|null>,"mock":<bool>,"received_utc":<iso>}
//        (one message per entity)
//   stdin (Python -> shim), one JSON object per line:
//     {"type":"belief_update","payload_json":"<canonical JSON string>"}
//        -> Ed25519-sign the payload_json UTF-8 bytes exactly as received
//           (never re-serialized, so Python/Node number formatting cannot
//           diverge), POST {payload_json, signature, consumer_public_key}
//           to http://127.0.0.1:<BELIEF_HA_PORT>/belief (the companion
//           integration's view on Home Assistant's own HTTP port)
//     {"type":"backfill_request","start_utc":<iso>,"end_utc":<iso>}
//        -> history query (chunked to <=10 entities), answered as "history"
//     {"type":"shutdown"} -> exit 0
//   Logs go to stderr only. The private key is never logged.
//
// Environment:
//   BELIEF_AUTHORITY_ID  Varco Authority ID; empty = do not connect
//   BELIEF_BRIDGE_URL    default ws://127.0.0.1:8787
//   BELIEF_HA_PORT       HA HTTP port on 127.0.0.1, default 8123
//   BELIEF_DATA_DIR      identity storage, default /data
//   BELIEF_LOG_LEVEL     debug|info|warning|error, default info
//   BELIEF_HEARTBEAT_MS  status heartbeat interval, default 60000. The
//                        current status is re-emitted every interval with
//                        "heartbeat":true and a monotonic "heartbeat_seq"
//                        so Python's freshness guard can tell a silent-
//                        but-connected path from a dead one (guard.py).
//                        Internal add-on communication only; the grant
//                        manifest is unchanged by heartbeats.
//   BELIEF_SHIM_MOCK=1   MOCK MODE for integration tests: no real connection,
//                        stdin {"type":"mock_observation",...} is relayed as
//                        an observation and status "connected" is reported.
//                        Never set this in the add-on configuration.

import { generateKeyPairSync } from "node:crypto";
import { chmodSync, existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { createInterface } from "node:readline";
import { VarcoConnectionStrategy, consumerIdentityFromPrivateKey, createVarcoClient } from "@varco/client";

const FP2_ENTITIES = Array.from(
  { length: 11 },
  (_, i) => `binary_sensor.bedroom_presence_sensor_fp2_f9cb_presence_sensor_${i + 1}`,
);

// Phase 3b-1 sleep inputs (owner decision 2026-12-28: these belong to the
// phantom grant, not the smart-home grant). Read/subscribe/history only;
// recorded raw in the extension DB, not yet used by the FP2 belief model.
// Screen-dark/interactive-off is not proof of sleep (the sleep app darkens
// the screen while the phone stays awake), so several weak signals are
// collected for the sleep-belief model instead of one decisive one.
const SLEEP_ENTITIES = [
  "input_boolean.shui_mian_ji_ce",
  "sensor.sleepd_pinekasu_state",
  "binary_sensor.scv37_interactive",
  "sensor.scv37_sleep_confidence",
  "binary_sensor.scv37_doze_mode",
  "binary_sensor.scv37_device_locked",
  "binary_sensor.scv37_keyguard_locked",
  "sensor.scv37_last_used_app",
  "binary_sensor.scv37_is_charging",
  "sensor.scv37_battery_state",
  "sensor.scv37_charger_type",
  "sensor.scv37_do_not_disturb_sensor",
  "sensor.scv37_next_alarm",
  "sensor.scv37_light_sensor",
  "sensor.scv37_detected_activity",
];

const ENTITIES = [...FP2_ENTITIES, ...SLEEP_ENTITIES];

// Grant manifest: entities/actions unchanged since 0.2.0, so the
// manifest version stays "0.2.0" even though the add-on is 0.3.0 --
// changing the manifest would force a grant re-approval for no scope
// change (heartbeat/guard/epsilon are add-on-internal).
const MANIFEST = {
  name: "Belief Shadow (phantom)",
  version: "0.2.0",
  read_entities: ENTITIES,
  subscriptions: ENTITIES,
  history: ENTITIES,
  actions: [],
  camera_snapshots: [],
};

const MOCK = process.env.BELIEF_SHIM_MOCK === "1";
const AUTHORITY_ID = (process.env.BELIEF_AUTHORITY_ID || "").trim();
const BRIDGE_URL = (process.env.BELIEF_BRIDGE_URL || "ws://127.0.0.1:8787").trim();
const HA_PORT = Number(process.env.BELIEF_HA_PORT || "8123");
const BELIEF_URL = process.env.BELIEF_BELIEF_URL || `http://127.0.0.1:${HA_PORT}/belief`;

// Destination allowlist (compensating control for host_network: true).
// The add-on shares the host network namespace only because the Varco
// bridge listens on 127.0.0.1 alone. In exchange, this shim refuses to
// talk to anything except the two loopback destinations it exists for:
// the bridge WebSocket and the companion integration's /belief view.
// Any other configured destination is a startup error, never a fallback.
// See docs/security-host-network.md in the repository.
function assertLoopbackDestination(rawUrl, { protocols, pathname = null, label }) {
  let url;
  try {
    url = new URL(rawUrl);
  } catch {
    throw new Error(`${label} is not a valid URL: ${rawUrl}`);
  }
  if (!protocols.includes(url.protocol)) {
    throw new Error(`${label} protocol ${url.protocol} is not allowlisted`);
  }
  if (url.hostname !== "127.0.0.1") {
    throw new Error(`${label} host ${url.hostname} is not allowlisted (127.0.0.1 only)`);
  }
  if (url.username || url.password) {
    throw new Error(`${label} must not carry credentials`);
  }
  if (pathname !== null && url.pathname !== pathname) {
    throw new Error(`${label} path ${url.pathname} is not allowlisted (${pathname} only)`);
  }
  return url;
}
assertLoopbackDestination(BRIDGE_URL, { protocols: ["ws:"], label: "BELIEF_BRIDGE_URL" });
assertLoopbackDestination(BELIEF_URL, {
  protocols: ["http:"],
  pathname: "/belief",
  label: "BELIEF_BELIEF_URL",
});
const DATA_DIR = process.env.BELIEF_DATA_DIR || "/data";
const CONNECT_RETRY_MS = Math.max(1000, Number(process.env.BELIEF_CONNECT_RETRY_MS || "30000") || 30000);
const HISTORY_CHUNK = 10; // Authority limit: max 10 entities per history query.
const HEARTBEAT_MS = Math.max(1000, Number(process.env.BELIEF_HEARTBEAT_MS || "60000") || 60000);

const LEVELS = { debug: 10, info: 20, warning: 30, error: 40 };
const LOG_LEVEL = LEVELS[process.env.BELIEF_LOG_LEVEL] ?? LEVELS.info;
function log(level, message) {
  if ((LEVELS[level] ?? LEVELS.info) >= LOG_LEVEL) {
    process.stderr.write(`[belief-shim] ${level}: ${message}\n`);
  }
}

function emit(obj) {
  process.stdout.write(`${JSON.stringify(obj)}\n`);
}

let identity = null;
let lastStatusKey = null;
let currentStatus = null;
let currentStatusExtra = {};
let heartbeatSeq = 0;
function emitStatus(status, extra = {}, heartbeat = false) {
  currentStatus = status;
  currentStatusExtra = extra;
  const key = `${status}|${extra.detail || ""}|${extra.pairing_code || ""}`;
  // Change-driven emits are deduplicated; heartbeats always go out so
  // Python sees continuing liveness even when nothing changes.
  if (!heartbeat && key === lastStatusKey) return;
  lastStatusKey = key;
  emit({
    type: "status",
    status,
    subscription_state: status,
    consumer_public_key: identity?.publicKey ?? null,
    mock: MOCK,
    detail: extra.detail ?? null,
    pairing_code: extra.pairing_code ?? null,
    request_id: extra.request_id ?? null,
    heartbeat,
    heartbeat_seq: heartbeatSeq,
    received_utc: new Date().toISOString(),
  });
}

// 60 s heartbeat: re-emit the current status so the Python freshness
// guard's liveness clock keeps advancing while the path is alive, and
// stops advancing if this shim or the connection path dies.
const heartbeatTimer = setInterval(() => {
  if (currentStatus === null) return;
  heartbeatSeq += 1;
  emitStatus(currentStatus, currentStatusExtra, true);
}, HEARTBEAT_MS);
heartbeatTimer.unref?.();

// ---------------------------------------------------------------- identity

function b64url(buf) {
  return Buffer.from(buf).toString("base64url");
}

function loadOrCreateIdentity() {
  mkdirSync(DATA_DIR, { recursive: true });
  const path = join(DATA_DIR, "consumer_identity.json");
  if (existsSync(path)) {
    const parsed = JSON.parse(readFileSync(path, "utf8"));
    const seed = parsed.private_key_seed;
    if (typeof seed !== "string" || Buffer.from(seed, "base64url").length !== 32) {
      // Refuse to overwrite: replacing the key would silently become a
      // different consumer and orphan the approved grant.
      throw new Error("consumer_identity.json is present but has no valid 32-byte private_key_seed");
    }
    try { chmodSync(path, 0o600); } catch { /* best effort */ }
    return consumerIdentityFromPrivateKey(seed);
  }
  // Generate with Node crypto and extract the 32-byte Ed25519 seed from the
  // PKCS#8 DER encoding (fixed 16-byte prefix + seed).
  const { privateKey } = generateKeyPairSync("ed25519");
  const der = privateKey.export({ type: "pkcs8", format: "der" });
  const prefix = Buffer.from("302e020100300506032b657004220420", "hex");
  if (der.length !== prefix.length + 32 || !der.subarray(0, prefix.length).equals(prefix)) {
    throw new Error("unexpected Ed25519 PKCS#8 encoding; cannot extract seed");
  }
  const seed = b64url(der.subarray(prefix.length));
  const created = consumerIdentityFromPrivateKey(seed);
  const tmp = `${path}.tmp`;
  writeFileSync(tmp, `${JSON.stringify({
    version: 1,
    private_key_seed: seed,
    public_key: created.publicKey,
    created_utc: new Date().toISOString(),
  })}\n`, { mode: 0o600 });
  renameSync(tmp, path);
  chmodSync(path, 0o600);
  log("info", "generated a new consumer identity (public key is reported via status)");
  return created;
}

// ------------------------------------------------------------- belief POST

async function forwardBeliefUpdate(payloadJson) {
  if (!identity) {
    log("error", "belief_update dropped: no consumer identity");
    return;
  }
  if (typeof payloadJson !== "string" || payloadJson.length === 0) {
    log("warning", "belief_update dropped: payload_json is not a non-empty string");
    return;
  }
  try {
    // Sign the exact UTF-8 bytes of payload_json as received from Python.
    // Never parse/re-serialize it: number formatting differs between
    // Python and Node, and the companion verifies over these bytes.
    const signature = await identity.sign(new TextEncoder().encode(payloadJson));
    const response = await fetch(BELIEF_URL, {
      method: "POST",
      redirect: "error",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ payload_json: payloadJson, signature, consumer_public_key: identity.publicKey }),
      signal: AbortSignal.timeout(5000),
    });
    if (!response.ok) {
      log("warning", `belief update POST ${BELIEF_URL} -> HTTP ${response.status}`);
    } else {
      log("debug", `belief update POST ${BELIEF_URL} -> HTTP ${response.status}`);
    }
  } catch (err) {
    // Never crash on a failed belief POST; the next tick retries naturally.
    log("warning", `belief update POST failed: ${err instanceof Error ? err.message : String(err)}`);
  }
}

// ------------------------------------------------------------- observations

function emitObservation(source, entityId, state, lastChanged, extra = {}) {
  emit({
    type: "observation",
    source,
    entity_id: entityId,
    // Missing entity/state is reported as "unknown", never as absent.
    state: state ?? "unknown",
    attributes: {},
    last_changed: lastChanged ?? null,
    received_utc: new Date().toISOString(),
    ...extra,
  });
}

function onSubscriptionEvent(event) {
  const source = event?.type === "state_snapshot" ? "snapshot" : "subscribe";
  const states = event?.states && typeof event.states === "object" ? event.states : {};
  for (const [entityId, payload] of Object.entries(states)) {
    if (!ENTITIES.includes(entityId)) continue;
    // State payloads carry last_changed only (no last_updated/last_reported);
    // freshness is judged from received_utc + subscription liveness.
    emitObservation(source, entityId, payload?.state ?? null, payload?.last_changed ?? null);
  }
}

// ------------------------------------------------------------------- client

let client = null;
let connected = false;
let shuttingDown = false;

async function connectAndSubscribe() {
  await client.connect();
  await client.subscribeEntities(ENTITIES, onSubscriptionEvent);
  connected = true;
  emitStatus("connected");
  log("info", `subscribed to ${ENTITIES.length} entities (FP2 + sleep inputs) via relay`);
}

async function startConsumer() {
  if (MOCK) {
    // Mock mode (integration tests only): report connected, relay
    // mock_observation stdin lines as observations, never touch the bridge.
    connected = true;
    emitStatus("connected", { detail: "mock mode: no real Varco connection" });
    log("warning", "BELIEF_SHIM_MOCK=1: mock mode, no real Varco connection");
    return;
  }
  if (!AUTHORITY_ID) {
    emitStatus("unconfigured", { detail: "authority_id is not set; not connecting" });
    log("warning", "authority_id is not set; waiting unconfigured (belief signing still active)");
    return;
  }
  client = createVarcoClient({
    authorityId: AUTHORITY_ID,
    bridgeUrl: BRIDGE_URL,
    manifest: MANIFEST,
    identity,
    connectionStrategy: VarcoConnectionStrategy.Relay,
    reconnect: true,
    warn: (message) => log("warning", `varco client: ${message}`),
    onTransportStatus: (status) => {
      log("debug", `transport: ${status.mode} ${status.detail || ""}`);
      if (status.detail?.startsWith("reconnecting")) {
        connected = false;
        emitStatus("disconnected", { detail: status.detail });
      } else if (/authenticated|reconnected/.test(status.detail || "")) {
        // The client re-subscribes itself after a drop and re-sends a
        // snapshot through the same callback. Do not gate on `connected`:
        // the reconnecting branch above cleared it, which previously left
        // the reported status stuck at disconnected after a successful
        // reconnect (observed live 2026-12-28).
        connected = true;
        emitStatus("connected");
      }
    },
  });

  try {
    await connectAndSubscribe();
    return;
  } catch (err) {
    log("info", `initial connect failed (${err instanceof Error ? err.message : String(err)}); requesting access once`);
  }

  // Exactly one access request per process start. No automatic re-request
  // loop: if this fails or is refused, only connect is retried, and a human
  // decides about re-applying (design §6).
  try {
    const result = await client.requestAccess();
    emitStatus("awaiting_approval", {
      detail: `access request ${result.status}; waiting for owner approval in the Varco panel`,
      pairing_code: result.pairing_code ?? null,
      request_id: result.request_id ?? null,
    });
    log("info", "access requested; waiting for owner approval");
  } catch (err) {
    emitStatus("error", {
      detail: `access request failed: ${err instanceof Error ? err.message : String(err)}`,
    });
    log("error", `access request failed: ${err instanceof Error ? err.message : String(err)}`);
  }

  while (!shuttingDown) {
    await new Promise((resolve) => setTimeout(resolve, CONNECT_RETRY_MS));
    if (shuttingDown) return;
    try {
      await connectAndSubscribe();
      return;
    } catch (err) {
      log("debug", `connect retry failed: ${err instanceof Error ? err.message : String(err)}`);
    }
  }
}

// ------------------------------------------------------------------ backfill

async function handleBackfill(msg) {
  const startUtc = msg.start_utc ?? msg.start_time ?? null;
  const endUtc = msg.end_utc ?? msg.end_time ?? null;
  const requested = Array.isArray(msg.entity_ids) ? msg.entity_ids.filter((e) => ENTITIES.includes(e)) : ENTITIES;
  const emitHistory = (history, error) => {
    for (const entityId of requested) {
      emit({
        type: "history",
        entity_id: entityId,
        points: Array.isArray(history?.[entityId]) ? history[entityId] : [],
        start_utc: startUtc,
        end_utc: endUtc,
        error,
        mock: MOCK,
        received_utc: new Date().toISOString(),
      });
    }
  };
  if (MOCK) {
    emitHistory({}, null);
    return;
  }
  if (!client || !connected) {
    emitHistory({}, "not connected");
    return;
  }
  try {
    const history = {};
    for (let i = 0; i < requested.length; i += HISTORY_CHUNK) {
      const chunk = requested.slice(i, i + HISTORY_CHUNK);
      const part = await client.queryHistory(chunk, { start_time: startUtc, end_time: endUtc });
      if (part && typeof part === "object") Object.assign(history, part);
    }
    emitHistory(history, null);
  } catch (err) {
    const detail = err instanceof Error ? err.message : String(err);
    log("warning", `backfill failed: ${detail}`);
    emitHistory({}, detail);
  }
}

// --------------------------------------------------------------------- main

const pendingForwards = new Set();

async function shutdown(code) {
  if (shuttingDown) return;
  shuttingDown = true;
  // Let in-flight belief POSTs land (bounded by their own 5s timeout) so
  // the last tick before a stop is not silently dropped.
  await Promise.allSettled([...pendingForwards]);
  try { await client?.close(); } catch { /* already closed */ }
  process.exit(code);
}

try {
  identity = loadOrCreateIdentity();
} catch (err) {
  log("error", `identity unavailable: ${err instanceof Error ? err.message : String(err)}`);
  emitStatus("error", { detail: `identity unavailable: ${err instanceof Error ? err.message : String(err)}` });
}

const rl = createInterface({ input: process.stdin, crlfDelay: Infinity });
rl.on("line", (line) => {
  const trimmed = line.trim();
  if (!trimmed) return;
  let msg;
  try {
    msg = JSON.parse(trimmed);
  } catch {
    log("warning", "ignoring non-JSON stdin line");
    return;
  }
  switch (msg.type) {
    case "belief_update": {
      const forward = forwardBeliefUpdate(msg.payload_json);
      pendingForwards.add(forward);
      void forward.finally(() => pendingForwards.delete(forward));
      break;
    }
    case "backfill_request":
      void handleBackfill(msg);
      break;
    case "mock_observation": {
      // Mock mode only: relay an injected observation for integration tests.
      if (!MOCK) {
        log("warning", "mock_observation received but mock mode is off; ignoring");
        break;
      }
      const obs = msg.observation ?? msg.payload ?? msg;
      if (typeof obs.entity_id === "string" && ENTITIES.includes(obs.entity_id)) {
        emitObservation(obs.source === "snapshot" ? "snapshot" : "subscribe", obs.entity_id, obs.state ?? null, obs.last_changed ?? null, { mock: true });
      } else {
        log("warning", "mock_observation with missing/unknown entity_id; ignoring");
      }
      break;
    }
    case "shutdown":
      void shutdown(0);
      break;
    default:
      log("warning", `ignoring unknown stdin message type: ${String(msg.type)}`);
  }
});
rl.on("close", () => { void shutdown(0); });
process.on("SIGTERM", () => { void shutdown(0); });
process.on("SIGINT", () => { void shutdown(0); });

if (identity) {
  void startConsumer().catch((err) => {
    log("error", `consumer start failed: ${err instanceof Error ? err.message : String(err)}`);
    emitStatus("error", { detail: err instanceof Error ? err.message : String(err) });
  });
}
