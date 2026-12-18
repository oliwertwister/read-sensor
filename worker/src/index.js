const DEFAULT_DEVICE = "sensor-node-01";
const DEFAULT_METRIC = "cpu_temperature";
const DEFAULT_HISTORY_LIMIT = 288;
const MAX_HISTORY_LIMIT = 10000;
const MAX_BODY_BYTES = 4096;
const DEFAULT_RETENTION_DAYS = 30;
const MAX_RETENTION_DAYS = 30;
const GITHUB_API_VERSION = "2026-03-10";
const MODEL_CUBE_READ_PREFIX = "/api/v1/model-cube/";
const MODEL_CUBE_UPLOAD_PREFIX = "/api/v1/model-cube-upload/";
const MODEL_CUBE_AUTH_CHECK = "/api/v1/model-cube-upload-auth-check";
const MODEL_CUBE_PREFLIGHT = "/api/v1/model-cube-upload-preflight";
const MODEL_RUNS_PATH = "/api/v1/model-runs";
const MODEL_CUBE_KEY_PREFIX = "icon-eu/";
const MAX_MODEL_KEY_LENGTH = 512;
const MAX_MODEL_UPLOAD_BYTES = 2 * 1024 * 1024;
const MODEL_RUN_MAX_AGE_MS = 48 * 60 * 60 * 1000;
const MODEL_RUN_MAX_FUTURE_MS = 60 * 60 * 1000;
const MODEL_STORAGE_SAFETY_BYTES = 7 * 1024 * 1024 * 1024;
const MAX_OBJECTS_PER_MODEL_RUN = 2000;
const MAX_MODEL_RUN_BYTES = 120 * 1024 * 1024;
const GITHUB_OIDC_ISSUER = "https://token.actions.githubusercontent.com";
const GITHUB_OIDC_AUDIENCE = "read-sensor-r2-upload";
let githubOidcKeysCache = { expiresAt: 0, keys: [] };

const validName = (value) =>
  typeof value === "string" && /^[A-Za-z0-9_.:-]{1,64}$/.test(value);

const validUnit = (value) =>
  typeof value === "string" && /^[A-Za-z0-9%_+./\u00b0-]{0,16}$/u.test(value);

function allowedOrigins(env) {
  return (env.CORS_ORIGINS || "https://oliwertwister.github.io")
    .split(",")
    .map((origin) => origin.trim())
    .filter(Boolean);
}

function corsHeaders(request, env) {
  const origin = request.headers.get("origin");
  const allowed = allowedOrigins(env);
  if (!origin || !allowed.includes(origin)) return {};
  return {
    "access-control-allow-origin": origin,
    "access-control-allow-methods": "GET, HEAD, OPTIONS",
    "access-control-allow-headers": "content-type, range",
    "access-control-max-age": "86400",
    vary: "Origin",
  };
}

function json(request, env, data, status = 200, extraHeaders = {}) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      ...corsHeaders(request, env),
      "content-type": "application/json; charset=utf-8",
      "cache-control": "no-store",
      "x-content-type-options": "nosniff",
      ...extraHeaders,
    },
  });
}

function bearerToken(request) {
  const match = /^Bearer ([A-Za-z0-9_-]{32,256})$/.exec(
    request.headers.get("authorization") || "",
  );
  return match?.[1] || null;
}

function modelBearerToken(request) {
  const match = /^Bearer ([A-Za-z0-9_.-]{32,8192})$/.exec(
    request.headers.get("authorization") || "",
  );
  const token = match?.[1] || null;
  if (!token) return null;
  if (token.includes(".")) {
    const parts = token.split(".");
    if (parts.length !== 3 || parts.some((part) => !/^[A-Za-z0-9_-]+$/.test(part))) return null;
  }
  return token;
}

async function sha256Hex(value) {
  const digest = await crypto.subtle.digest(
    "SHA-256",
    new TextEncoder().encode(value),
  );
  return [...new Uint8Array(digest)]
    .map((byte) => byte.toString(16).padStart(2, "0"))
    .join("");
}

function retentionDays(env) {
  const configured = Number(env.RETENTION_DAYS);
  if (!Number.isInteger(configured) || configured < 1) return DEFAULT_RETENTION_DAYS;
  return Math.min(configured, MAX_RETENTION_DAYS);
}

function normalizedTimestamp(value, env) {
  if (typeof value !== "string") return null;
  const timestamp = Date.parse(value);
  if (!Number.isFinite(timestamp)) return null;

  const now = Date.now();
  const oldest = now - retentionDays(env) * 24 * 60 * 60 * 1000;
  if (timestamp < oldest || timestamp > now + 5 * 60 * 1000) return null;
  return new Date(timestamp).toISOString();
}

async function pruneExpiredReadings(env, now = Date.now()) {
  const cutoff = new Date(now - retentionDays(env) * 24 * 60 * 60 * 1000).toISOString();
  const result = await env.DB.prepare(
    "DELETE FROM readings WHERE recorded_at < ?",
  ).bind(cutoff).run();
  return { cutoff, changes: result.meta?.changes || 0 };
}

async function parseIngestBody(request) {
  if (!(request.headers.get("content-type") || "").toLowerCase().startsWith("application/json")) {
    return { error: "content_type_must_be_json", status: 415 };
  }

  const text = await request.text();
  if (new TextEncoder().encode(text).byteLength > MAX_BODY_BYTES) {
    return { error: "payload_too_large", status: 413 };
  }

  try {
    const body = JSON.parse(text);
    if (!body || typeof body !== "object" || Array.isArray(body)) {
      return { error: "invalid_payload", status: 400 };
    }
    return { body };
  } catch {
    return { error: "invalid_json", status: 400 };
  }
}

function historyLimit(value) {
  if (value === null) return DEFAULT_HISTORY_LIMIT;
  if (!/^\d+$/.test(value)) return null;
  return Math.min(Math.max(Number(value), 1), MAX_HISTORY_LIMIT);
}

function historyTimestamp(value) {
  if (value === null) return null;
  const timestamp = Date.parse(value);
  if (!Number.isFinite(timestamp)) return undefined;
  return new Date(timestamp).toISOString();
}

async function ingest(request, env) {
  const token = bearerToken(request);
  if (!token) return json(request, env, { error: "unauthorized" }, 401);

  const tokenHash = await sha256Hex(token);
  const credential = await env.DB.prepare(
    "SELECT device_id FROM devices WHERE token_hash = ? AND enabled = 1",
  )
    .bind(tokenHash)
    .first();
  if (!credential) return json(request, env, { error: "unauthorized" }, 401);

  const parsed = await parseIngestBody(request);
  if (parsed.error) {
    return json(request, env, { error: parsed.error }, parsed.status);
  }

  const body = parsed.body;
  const recordedAt = normalizedTimestamp(body.recorded_at, env);
  if (
    !validName(body.device_id) ||
    body.device_id !== credential.device_id ||
    !validName(body.metric) ||
    typeof body.value !== "number" ||
    !Number.isFinite(body.value) ||
    Math.abs(body.value) > 1e12 ||
    !validUnit(body.unit || "") ||
    !recordedAt
  ) {
    return json(request, env, { error: "invalid_payload" }, 400);
  }

  const unit = body.unit || "";
  const inserted = await env.DB.prepare(
    "INSERT OR IGNORE INTO readings(device_id, metric, value, unit, recorded_at) VALUES(?, ?, ?, ?, ?)",
  )
    .bind(body.device_id, body.metric, body.value, unit, recordedAt)
    .run();

  await env.DB.prepare(
    `INSERT INTO latest_readings(device_id, metric, value, unit, recorded_at)
     VALUES(?, ?, ?, ?, ?)
     ON CONFLICT(device_id, metric) DO UPDATE SET
       value = excluded.value,
       unit = excluded.unit,
       recorded_at = excluded.recorded_at
     WHERE excluded.recorded_at >= latest_readings.recorded_at`,
  )
    .bind(body.device_id, body.metric, body.value, unit, recordedAt)
    .run();

  const cutoff = new Date(
    Date.now() - retentionDays(env) * 24 * 60 * 60 * 1000,
  ).toISOString();
  await env.DB.prepare(
    "DELETE FROM readings WHERE device_id = ? AND metric = ? AND recorded_at < ?",
  )
    .bind(body.device_id, body.metric, cutoff)
    .run();

  const stored = (inserted.meta?.changes || 0) > 0;
  return json(
    request,
    env,
    { ok: true, stored, device_id: body.device_id, recorded_at: recordedAt },
    stored ? 201 : 200,
  );
}

async function history(request, env, url) {
  const device = url.searchParams.get("device") || DEFAULT_DEVICE;
  const metric = url.searchParams.get("metric") || DEFAULT_METRIC;
  const limit = historyLimit(url.searchParams.get("limit"));
  const since = historyTimestamp(url.searchParams.get("since"));
  const until = historyTimestamp(url.searchParams.get("until"));
  if (
    !validName(device) || !validName(metric) || limit === null ||
    since === undefined || until === undefined ||
    (since && until && since > until)
  ) {
    return json(request, env, { error: "invalid_query" }, 400);
  }

  const clauses = ["device_id = ?", "metric = ?"];
  const values = [device, metric];
  if (since) { clauses.push("recorded_at >= ?"); values.push(since); }
  if (until) { clauses.push("recorded_at <= ?"); values.push(until); }
  values.push(limit);

  const { results } = await env.DB.prepare(
    `SELECT device_id, metric, value, unit, recorded_at
     FROM readings
     WHERE ${clauses.join(" AND ")}
     ORDER BY recorded_at DESC
     LIMIT ?`,
  )
    .bind(...values)
    .all();

  return json(request, env, {
    device_id: device,
    metric,
    since,
    until,
    readings: results.reverse(),
  });
}

async function latest(request, env, url) {
  const device = url.searchParams.get("device") || DEFAULT_DEVICE;
  const metric = url.searchParams.get("metric") || DEFAULT_METRIC;
  if (!validName(device) || !validName(metric)) {
    return json(request, env, { error: "invalid_query" }, 400);
  }

  const reading = await env.DB.prepare(
    `SELECT device_id, metric, value, unit, recorded_at
     FROM latest_readings
     WHERE device_id = ? AND metric = ?`,
  )
    .bind(device, metric)
    .first();
  return json(request, env, { reading: reading || null });
}

async function devices(request, env) {
  const { results } = await env.DB.prepare(
    `SELECT l.device_id, d.label, l.metric, l.value, l.unit, l.recorded_at AS last_seen
     FROM latest_readings l
     JOIN devices d ON d.device_id = l.device_id
     WHERE d.enabled = 1
     ORDER BY d.label, l.metric`,
  ).all();
  return json(request, env, { devices: results });
}

const AVIATION_BASE = "https://aviationweather.gov/api/data";
const AVIATION_HEADERS = { "User-Agent": "read-sensor/1.1 weather-dashboard" };
const AVIATION_CATALOG_URL = "https://aviationweather.gov/data/cache/stations.cache.json.gz";
const AVIATION_CATALOG_TTL_MS = 6 * 60 * 60 * 1000;
let aviationCatalog = null;
let aviationCatalogLoadedAt = 0;

function validAviationStation(value) {
  return typeof value === "string" && /^[A-Z0-9]{3,8}$/.test(value);
}

function finiteUpstreamNumber(value) {
  if (
    typeof value !== "number" &&
    (typeof value !== "string" || value.trim() === "")
  ) return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

function normalizedAviationStation(station) {
  if (!station || typeof station !== "object") return null;
  const id = String(station.icaoId || station.id || "").toUpperCase();
  const lat = finiteUpstreamNumber(station.lat);
  const lon = finiteUpstreamNumber(station.lon);
  if (
    !validAviationStation(id) || lat === null || lon === null ||
    lat < -90 || lat > 90 || lon < -180 || lon > 180
  ) return null;
  const siteType = Array.isArray(station.siteType)
    ? station.siteType.filter((value) => typeof value === "string")
    : [];
  const elevation = finiteUpstreamNumber(station.elev);
  return {
    id,
    icao: typeof station.icaoId === "string" ? station.icaoId : id,
    iata: typeof station.iataId === "string" ? station.iataId : null,
    name: typeof station.site === "string" && station.site.trim()
      ? station.site.trim()
      : typeof station.name === "string" && station.name.trim()
        ? station.name.trim()
        : id,
    state: typeof station.state === "string" ? station.state : null,
    country: typeof station.country === "string" ? station.country : null,
    lat,
    lon,
    elev: elevation,
    metar: siteType.includes("METAR"),
    taf: siteType.includes("TAF"),
  };
}

async function responseJsonOrEmpty(response) {
  if (response.status === 204) return [];
  if (!response.ok) throw new Error(`AWC HTTP ${response.status}`);
  const payload = await response.json();
  if (!Array.isArray(payload) || payload.some((item) => !item || typeof item !== "object" || Array.isArray(item))) {
    throw new Error("AWC returned an invalid JSON record list");
  }
  return payload;
}

async function decodeGzipJson(response) {
  if (!response.ok) throw new Error(`AWC catalog HTTP ${response.status}`);
  const body = response.body;
  if (!body) return [];
  const stream = body.pipeThrough(new DecompressionStream("gzip"));
  const payload = await new Response(stream).json();
  if (!Array.isArray(payload) || payload.some((item) => !item || typeof item !== "object" || Array.isArray(item))) {
    throw new Error("AWC returned an invalid station catalog");
  }
  return payload;
}

async function loadAviationCatalog() {
  const now = Date.now();
  if (aviationCatalog && now - aviationCatalogLoadedAt < AVIATION_CATALOG_TTL_MS) {
    return aviationCatalog;
  }
  const response = await fetch(AVIATION_CATALOG_URL, { headers: AVIATION_HEADERS });
  const source = await decodeGzipJson(response);
  aviationCatalog = source
    .map(normalizedAviationStation)
    .filter((station) => station && (station.metar || station.taf));
  aviationCatalogLoadedAt = now;
  return aviationCatalog;
}

function aviationSearchScore(station, query) {
  const fields = [station.icao, station.iata, station.name, station.state, station.country]
    .filter(Boolean)
    .map((value) => String(value).toLowerCase());
  const q = query.toLowerCase();
  let score = 0;
  for (const field of fields) {
    if (field === q) score = Math.max(score, 100);
    else if (field.startsWith(q)) score = Math.max(score, 70);
    else if (field.includes(q)) score = Math.max(score, 40);
  }
  if (score > 0) {
    if (station.taf) score += 3;
    if (station.metar) score += 2;
  }
  return score;
}

function parseAviationBbox(value) {
  if (typeof value !== "string") return null;
  const fields = value.split(",").map((part) => part.trim());
  if (fields.length !== 4 || fields.some((part) => !/^-?\d+(?:\.\d+)?$/.test(part))) return null;
  const parts = fields.map(Number);
  if (parts.some((part) => !Number.isFinite(part))) return null;
  const [lat0, lon0, lat1, lon1] = parts;
  if (
    lat0 < -90 || lat0 > 90 || lat1 < -90 || lat1 > 90 ||
    lon0 < -180 || lon0 > 180 || lon1 < -180 || lon1 > 180 ||
    lat1 <= lat0 || lon1 <= lon0
  ) return null;
  if (lat1 - lat0 > 20 || lon1 - lon0 > 30) return null;
  return parts;
}

async function aviationStations(request, env, url) {
  const query = (url.searchParams.get("q") || "").trim();
  const bboxValue = url.searchParams.get("bbox");
  try {
    if (bboxValue) {
      const bbox = parseAviationBbox(bboxValue);
      if (!bbox) return json(request, env, { error: "invalid_bbox" }, 400);
      const upstream = new URL(`${AVIATION_BASE}/stationinfo`);
      upstream.searchParams.set("bbox", bbox.join(","));
      upstream.searchParams.set("format", "json");
      const stations = await responseJsonOrEmpty(await fetch(upstream, { headers: AVIATION_HEADERS }));
      const normalized = stations
        .map(normalizedAviationStation)
        .filter((station) => station && (station.metar || station.taf))
        .slice(0, 300);
      return json(request, env, { stations: normalized });
    }

    if (query.length < 2 || query.length > 64) {
      return json(request, env, { error: "invalid_query" }, 400);
    }
    const catalog = await loadAviationCatalog();
    const matches = catalog
      .map((station) => ({ station, score: aviationSearchScore(station, query) }))
      .filter(({ score }) => score > 0)
      .sort((a, b) => b.score - a.score || a.station.icao.localeCompare(b.station.icao))
      .slice(0, 30)
      .map(({ station }) => station);
    return json(request, env, { stations: matches });
  } catch (error) {
    console.error("aviation_stations_upstream", error);
    return json(request, env, { error: "aviation_stations_upstream" }, 502);
  }
}

async function aviationWeather(request, env, url) {
  const station = (url.searchParams.get("station") || "EDDB").trim().toUpperCase();
  if (!validAviationStation(station)) {
    return json(request, env, { error: "invalid_station" }, 400);
  }
  const stationUrl = `${AVIATION_BASE}/stationinfo?ids=${encodeURIComponent(station)}&format=json`;
  const metarUrl = `${AVIATION_BASE}/metar?ids=${encodeURIComponent(station)}&format=json&hours=3`;
  const tafUrl = `${AVIATION_BASE}/taf?ids=${encodeURIComponent(station)}&format=json`;
  try {
    const [stationResponse, metarResponse, tafResponse] = await Promise.all([
      fetch(stationUrl, { headers: AVIATION_HEADERS }),
      fetch(metarUrl, { headers: AVIATION_HEADERS }),
      fetch(tafUrl, { headers: AVIATION_HEADERS }),
    ]);
    const [stationInfo, metars, tafs] = await Promise.all([
      responseJsonOrEmpty(stationResponse),
      responseJsonOrEmpty(metarResponse),
      responseJsonOrEmpty(tafResponse),
    ]);
    const info = normalizedAviationStation(stationInfo[0]) || { id: station, icao: station, name: station };
    return json(request, env, { station, station_info: info, metar: metars[0] || null, taf: tafs[0] || null });
  } catch (error) {
    console.error("aviation_weather_upstream", error);
    return json(request, env, { error: "aviation_weather_upstream" }, 502);
  }
}

const OGIMET_SYNOP_URL = "https://www.ogimet.com/cgi-bin/getsynop";
const SYNOP_CACHE_SECONDS = 10 * 60;

function validWmoStation(value) {
  return typeof value === "string" && /^\d{5}$/.test(value);
}

function compactUtc(date) {
  const pad = (value) => String(value).padStart(2, "0");
  return `${date.getUTCFullYear()}${pad(date.getUTCMonth() + 1)}${pad(date.getUTCDate())}${pad(date.getUTCHours())}${pad(date.getUTCMinutes())}`;
}

function parseOgimetSynop(text, station) {
  let latest = null;
  for (const line of String(text || "").split(/\r?\n/)) {
    const columns = line.split(",");
    if (columns.length < 7 || columns[0].trim() !== station) continue;
    const raw = columns.slice(6).join(",").trim();
    if (!raw.startsWith("AAXX ")) continue;
    const dateParts = columns.slice(1, 6).map((value) => value.trim());
    if (!dateParts.every((value) => /^\d+$/.test(value))) continue;
    const [year, month, day, hour, minute] = dateParts.map(Number);
    if (
      !Number.isInteger(year) || year < 2000 || year > 2100 ||
      !Number.isInteger(month) || month < 1 || month > 12 ||
      !Number.isInteger(day) || day < 1 || day > 31 ||
      !Number.isInteger(hour) || hour < 0 || hour > 23 ||
      !Number.isInteger(minute) || minute < 0 || minute > 59
    ) continue;
    const timestamp = Date.UTC(year, month - 1, day, hour, minute);
    if (!Number.isFinite(timestamp)) continue;
    const observed = new Date(timestamp);
    if (
      observed.getUTCFullYear() !== year || observed.getUTCMonth() !== month - 1 ||
      observed.getUTCDate() !== day || observed.getUTCHours() !== hour ||
      observed.getUTCMinutes() !== minute
    ) continue;
    const record = {
      wmo: station,
      observation_time: observed.toISOString(),
      raw,
    };
    if (!latest || timestamp > Date.parse(latest.observation_time)) latest = record;
  }
  return latest;
}

async function synopWeather(request, env, url) {
  const station = (url.searchParams.get("station") || "10384").trim();
  if (!validWmoStation(station)) {
    return json(request, env, { error: "invalid_station" }, 400);
  }

  const cache = globalThis.caches?.default || null;
  const cacheKey = new Request(`https://read-sensor-cache.invalid/synop?station=${station}`);
  if (cache) {
    const cached = await cache.match(cacheKey);
    if (cached) return json(request, env, await cached.json());
  }

  const end = new Date();
  const begin = new Date(end.getTime() - 12 * 60 * 60 * 1000);
  const upstream = new URL(OGIMET_SYNOP_URL);
  upstream.searchParams.set("block", station.slice(0, 3));
  upstream.searchParams.set("begin", compactUtc(begin));
  upstream.searchParams.set("end", compactUtc(end));
  upstream.searchParams.set("header", "yes");
  upstream.searchParams.set("lang", "eng");

  try {
    const response = await fetch(upstream, {
      headers: { "User-Agent": "read-sensor/1.2 SYNOP dashboard" },
    });
    if (!response.ok) throw new Error(`OGIMET HTTP ${response.status}`);
    const record = parseOgimetSynop(await response.text(), station);
    const payload = record || { wmo: station, observation_time: null, raw: null };
    if (cache) {
      await cache.put(cacheKey, new Response(JSON.stringify(payload), {
        headers: {
          "content-type": "application/json; charset=utf-8",
          "cache-control": `public, max-age=${SYNOP_CACHE_SECONDS}`,
        },
      }));
    }
    return json(request, env, payload);
  } catch (error) {
    console.error("synop_weather_upstream", error);
    return json(request, env, { error: "synop_weather_upstream" }, 502);
  }
}


function modelCubeRelativePath(pathname, prefix) {
  if (!pathname.startsWith(prefix)) return null;
  let relative;
  try {
    relative = decodeURIComponent(pathname.slice(prefix.length));
  } catch {
    return null;
  }
  if (
    !relative || relative.length > MAX_MODEL_KEY_LENGTH ||
    relative.startsWith("/") || relative.endsWith("/") ||
    relative.includes("\\") || relative.includes("//") ||
    relative.split("/").some((part) => !part || part === "." || part === ".." || !/^[A-Za-z0-9._=-]+$/.test(part))
  ) return null;
  return relative;
}

function modelUploadRelativePathAllowed(relative, now = Date.now()) {
  if (relative === "latest.json") return true;
  const match = /^runs\/(\d{8}T\d{6}Z)\/(?:cube-manifest\.json|cube\.zarr\/.+)$/.exec(relative);
  if (!match) return false;
  const stamp = match[1];
  const run = Date.parse(`${stamp.slice(0,4)}-${stamp.slice(4,6)}-${stamp.slice(6,8)}T${stamp.slice(9,11)}:${stamp.slice(11,13)}:${stamp.slice(13,15)}Z`);
  if (!Number.isFinite(run)) return false;
  const hour = Number(stamp.slice(9,11));
  if (![0, 6, 12, 18].includes(hour) || stamp.slice(11,15) !== "0000") return false;
  return run >= now - MODEL_RUN_MAX_AGE_MS && run <= now + MODEL_RUN_MAX_FUTURE_MS;
}

function modelContentType(key) {
  if (key.endsWith(".json")) return "application/json; charset=utf-8";
  if (key.endsWith(".zarr")) return "application/octet-stream";
  return "application/octet-stream";
}

function modelCacheControl(relative) {
  return relative === "latest.json" || relative === "latest-cube.json"
    ? "public, max-age=60, must-revalidate"
    : "public, max-age=31536000, immutable";
}

function modelRange(value) {
  if (!value) return null;
  const match = /^bytes=(\d+)-(\d*)$/.exec(value.trim());
  if (!match) return undefined;
  const offset = Number(match[1]);
  const end = match[2] ? Number(match[2]) : null;
  if (!Number.isSafeInteger(offset) || offset < 0) return undefined;
  if (end !== null && (!Number.isSafeInteger(end) || end < offset)) return undefined;
  return end === null ? { offset } : { offset, length: end - offset + 1 };
}

function modelObjectHeaders(request, env, object, relative, ranged = false) {
  const headers = new Headers({
    ...corsHeaders(request, env),
    "content-type": object?.httpMetadata?.contentType || modelContentType(relative),
    "cache-control": modelCacheControl(relative),
    "accept-ranges": "bytes",
    "x-content-type-options": "nosniff",
  });
  if (object?.etag) headers.set("etag", object.etag);
  if (Number.isFinite(object?.size)) headers.set("content-length", String(ranged && object.range?.length ? object.range.length : object.size));
  if (ranged && object?.range && Number.isFinite(object.size)) {
    const offset = Number(object.range.offset || 0);
    const length = Number(object.range.length || 0);
    if (length > 0) headers.set("content-range", `bytes ${offset}-${offset + length - 1}/${object.size}`);
  }
  return headers;
}

function modelRunsLimit(value) {
  if (value === null) return 8;
  if (!/^\d+$/.test(value)) return null;
  const parsed = Number(value);
  if (!Number.isInteger(parsed) || parsed < 1 || parsed > 16) return null;
  return parsed;
}

function canonicalUtcTimestamp(value) {
  if (typeof value !== "string") return null;
  const timestamp = Date.parse(value);
  if (!Number.isFinite(timestamp)) return null;
  const canonical = new Date(timestamp).toISOString();
  if (canonical !== value && canonical.replace(".000Z", "Z") !== value) return null;
  return timestamp;
}

function validModelShape(shape) {
  return Boolean(
    shape && typeof shape === "object" && !Array.isArray(shape) &&
    ["time", "pressure_level", "latitude", "longitude"].every((key) =>
      Number.isSafeInteger(shape[key]) && shape[key] > 0
    )
  );
}

function sameModelShape(left, right) {
  return ["time", "pressure_level", "latitude", "longitude"].every((key) =>
    left[key] === right[key]
  );
}

function modelRunTimestamp(runId) {
  if (!/^(\d{8})T(\d{6})Z$/.test(runId)) return null;
  const expected = `${runId.slice(0, 4)}-${runId.slice(4, 6)}-${runId.slice(6, 8)}T${runId.slice(9, 11)}:${runId.slice(11, 13)}:${runId.slice(13, 15)}Z`;
  return canonicalUtcTimestamp(expected);
}

function validatedModelManifest(manifest, runId) {
  if (
    !manifest || typeof manifest !== "object" || Array.isArray(manifest) ||
    manifest.version !== 1 || manifest.format !== "zarr-v3" ||
    !validModelShape(manifest.shape) ||
    !Array.isArray(manifest.forecast_hours) ||
    !Array.isArray(manifest.valid_times) ||
    !Array.isArray(manifest.pressure_levels_hpa) ||
    !Array.isArray(manifest.variables) ||
    !manifest.variables.length ||
    manifest.variables.some((value) => typeof value !== "string" || !value || value.length > 64) ||
    new Set(manifest.variables).size !== manifest.variables.length
  ) return null;

  const runAt = canonicalUtcTimestamp(manifest.run_at);
  const expectedRunAt = modelRunTimestamp(runId);
  if (runAt === null || expectedRunAt === null || runAt !== expectedRunAt) return null;
  if (
    manifest.shape.time !== manifest.forecast_hours.length ||
    manifest.shape.time !== manifest.valid_times.length ||
    manifest.shape.pressure_level !== manifest.pressure_levels_hpa.length ||
    !manifest.forecast_hours.length ||
    manifest.forecast_hours.some((lead, index) =>
      !Number.isSafeInteger(lead) || lead < 0 ||
      (index > 0 && lead <= manifest.forecast_hours[index - 1])
    ) ||
    manifest.pressure_levels_hpa.some((level) =>
      !Number.isSafeInteger(level) || level <= 0
    ) ||
    new Set(manifest.pressure_levels_hpa).size !== manifest.pressure_levels_hpa.length
  ) return null;

  for (let index = 0; index < manifest.valid_times.length; index += 1) {
    const validAt = canonicalUtcTimestamp(manifest.valid_times[index]);
    if (validAt !== runAt + manifest.forecast_hours[index] * 60 * 60 * 1000) return null;
  }
  return manifest;
}

function validatedModelPointer(pointer) {
  if (
    !pointer || typeof pointer !== "object" || Array.isArray(pointer) ||
    pointer.version !== 1 || !validModelShape(pointer.shape) ||
    !Array.isArray(pointer.variables) || !pointer.variables.length ||
    pointer.variables.some((value) => typeof value !== "string" || !value || value.length > 64)
  ) return null;
  const runAt = canonicalUtcTimestamp(pointer.run_at);
  if (runAt === null) return null;
  const runId = new Date(runAt).toISOString().replace(/[-:]/g, "").replace(".000Z", "Z");
  if (
    !modelUploadRelativePathAllowed(`runs/${runId}/cube-manifest.json`) ||
    pointer.cube_url !== `runs/${runId}/cube.zarr` ||
    pointer.manifest_url !== `runs/${runId}/cube-manifest.json`
  ) return null;
  return { ...pointer, runId };
}

function validZarrMetadata(metadata) {
  if (
    !metadata || typeof metadata !== "object" || Array.isArray(metadata) ||
    metadata.zarr_format !== 3 ||
    !["group", "array"].includes(metadata.node_type)
  ) return false;
  if (metadata.node_type === "array") {
    return Boolean(
      Array.isArray(metadata.shape) && metadata.shape.length > 0 &&
      metadata.shape.every((size) => Number.isSafeInteger(size) && size > 0) &&
      typeof metadata.data_type === "string" && metadata.data_type
    );
  }
  return true;
}

function modelRunPrefixId(prefix) {
  const match = /^icon-eu\/runs\/(\d{8}T\d{6}Z)\/$/.exec(prefix || "");
  return match?.[1] || null;
}

async function modelRunsManifest(request, env, url) {
  if (!env.MODEL_CUBE) return json(request, env, { error: "model_cube_unavailable" }, 503);
  const limit = modelRunsLimit(url.searchParams.get("limit"));
  if (limit === null) return json(request, env, { error: "invalid_query" }, 400);

  const listed = await env.MODEL_CUBE.list({
    prefix: `${MODEL_CUBE_KEY_PREFIX}runs/`,
    delimiter: "/",
    limit: 1000,
  });
  const runIds = (listed.delimitedPrefixes || [])
    .map(modelRunPrefixId)
    .filter(Boolean)
    .sort()
    .reverse()
    .slice(0, limit);

  const runs = [];
  for (const runId of runIds) {
    const relativeManifest = `runs/${runId}/cube-manifest.json`;
    const object = await env.MODEL_CUBE.get(MODEL_CUBE_KEY_PREFIX + relativeManifest);
    if (!object) continue;
    try {
      const manifest = JSON.parse(await new Response(object.body).text());
      const validated = validatedModelManifest(manifest, runId);
      if (!validated) {
        console.warn("invalid_model_cube_manifest", runId);
        continue;
      }
      runs.push({
        id: runId,
        run_at: validated.run_at,
        forecast_hours: validated.forecast_hours,
        valid_times: validated.valid_times,
        shape: validated.shape,
        variables: validated.variables,
        cube_url: `runs/${runId}/cube.zarr`,
        manifest_url: relativeManifest,
      });
    } catch (error) {
      console.warn("invalid_model_cube_manifest", runId, String(error));
    }
  }

  return json(request, env, {
    version: 1,
    generated_at: new Date().toISOString(),
    count: runs.length,
    runs,
  }, 200, { "cache-control": "public, max-age=60, must-revalidate" });
}

async function modelCubeRead(request, env, url) {
  if (!env.MODEL_CUBE) return json(request, env, { error: "model_cube_unavailable" }, 503);
  const relative = modelCubeRelativePath(url.pathname, MODEL_CUBE_READ_PREFIX);
  if (!relative) return json(request, env, { error: "invalid_model_path" }, 400);
  const key = MODEL_CUBE_KEY_PREFIX + relative;
  if (request.method === "HEAD") {
    const object = await env.MODEL_CUBE.head(key);
    if (!object) return json(request, env, { error: "not_found" }, 404);
    return new Response(null, { status: 200, headers: modelObjectHeaders(request, env, object, relative) });
  }
  const range = modelRange(request.headers.get("range"));
  if (range === undefined) return json(request, env, { error: "invalid_range" }, 416);
  const object = await env.MODEL_CUBE.get(key, range ? { range } : undefined);
  if (!object) return json(request, env, { error: "not_found" }, 404);
  return new Response(object.body, {
    status: range ? 206 : 200,
    headers: modelObjectHeaders(request, env, object, relative, Boolean(range)),
  });
}

function decodeJwtPart(value) {
  const normalized = value.replace(/-/g, "+").replace(/_/g, "/").padEnd(Math.ceil(value.length / 4) * 4, "=");
  const binary = atob(normalized);
  return Uint8Array.from(binary, (char) => char.charCodeAt(0));
}

function decodeJwtJson(value) {
  return JSON.parse(new TextDecoder().decode(decodeJwtPart(value)));
}

async function githubOidcKeys() {
  const now = Date.now();
  if (githubOidcKeysCache.expiresAt > now && githubOidcKeysCache.keys.length) return githubOidcKeysCache.keys;
  const discoveryResponse = await fetch(`${GITHUB_OIDC_ISSUER}/.well-known/openid-configuration`);
  if (!discoveryResponse.ok) throw new Error(`GitHub OIDC discovery HTTP ${discoveryResponse.status}`);
  const discovery = await discoveryResponse.json();
  const jwksResponse = await fetch(discovery.jwks_uri);
  if (!jwksResponse.ok) throw new Error(`GitHub OIDC JWKS HTTP ${jwksResponse.status}`);
  const jwks = await jwksResponse.json();
  githubOidcKeysCache = { expiresAt: now + 60 * 60 * 1000, keys: jwks.keys || [] };
  return githubOidcKeysCache.keys;
}

async function githubOidcValidation(token, env) {
  const parts = token.split(".");
  if (parts.length !== 3) return { ok: false, reason: "jwt_parts" };
  let header;
  let payload;
  try {
    header = decodeJwtJson(parts[0]);
    payload = decodeJwtJson(parts[1]);
  } catch {
    return { ok: false, reason: "jwt_decode" };
  }
  const safeClaims = {
    iss: payload.iss || null,
    aud: payload.aud || null,
    repository: payload.repository || null,
    ref: payload.ref || null,
    event_name: payload.event_name || null,
    environment: payload.environment || null,
    repository_visibility: payload.repository_visibility || null,
    runner_environment: payload.runner_environment || null,
    workflow_ref: payload.workflow_ref || null,
    sub: payload.sub || null,
    alg: header.alg || null,
    kid: header.kid || null,
  };
  if (header.alg !== "RS256" || typeof header.kid !== "string") return { ok: false, reason: "jwt_header", safeClaims };
  const expectedRepository = `${env.GITHUB_OWNER || "oliwertwister"}/${env.GITHUB_REPOSITORY || "read-sensor"}`;
  const expectedRef = `refs/heads/${env.GITHUB_REF || "main"}`;
  const audience = Array.isArray(payload.aud) ? payload.aud : [payload.aud];
  const now = Math.floor(Date.now() / 1000);
  if (payload.iss !== GITHUB_OIDC_ISSUER) return { ok: false, reason: "issuer", safeClaims };
  if (!audience.includes(GITHUB_OIDC_AUDIENCE)) return { ok: false, reason: "audience", safeClaims };
  if (payload.repository !== expectedRepository) return { ok: false, reason: "repository", safeClaims };
  if (payload.ref !== expectedRef) return { ok: false, reason: "ref", safeClaims };
  if (!["push", "workflow_dispatch"].includes(payload.event_name)) return { ok: false, reason: "event_name", safeClaims };
  if (!Number.isFinite(payload.exp) || payload.exp <= now) return { ok: false, reason: "expired", safeClaims };
  if (Number.isFinite(payload.nbf) && payload.nbf > now + 30) return { ok: false, reason: "not_before", safeClaims };
  let keys;
  try {
    keys = await githubOidcKeys();
  } catch (error) {
    console.error("github_oidc_jwks_failed", error);
    return { ok: false, reason: "jwks_fetch", safeClaims };
  }
  const jwk = keys.find((key) => key.kid === header.kid && key.kty === "RSA");
  if (!jwk) return { ok: false, reason: "jwks_kid", safeClaims };
  let verified = false;
  try {
    const key = await crypto.subtle.importKey(
      "jwk", jwk,
      { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" },
      false, ["verify"],
    );
    const signed = new TextEncoder().encode(`${parts[0]}.${parts[1]}`);
    verified = await crypto.subtle.verify(
      { name: "RSASSA-PKCS1-v1_5" }, key, decodeJwtPart(parts[2]), signed,
    );
  } catch (error) {
    console.error("github_oidc_signature_failed", error);
    return { ok: false, reason: "signature_error", safeClaims };
  }
  if (!verified) return { ok: false, reason: "signature_invalid", safeClaims };
  return { ok: true, reason: "ok", safeClaims };
}

async function githubOidcAuthorized(token, env) {
  return (await githubOidcValidation(token, env)).ok;
}

async function modelUploadAuthCheck(request, env) {
  const supplied = modelBearerToken(request);
  if (!supplied) return json(request, env, { ok: false, reason: "missing_bearer" }, 401);
  if (supplied.split(".").length !== 3) {
    const ok = await modelUploadAuthorized(request, env);
    return json(request, env, { ok, reason: ok ? "shared_secret" : "unauthorized" }, ok ? 200 : 401);
  }
  const validation = await githubOidcValidation(supplied, env);
  return json(
    request, env,
    { ok: validation.ok, reason: validation.reason, claims: validation.safeClaims || null },
    validation.ok ? 200 : 401,
  );
}

async function modelUploadAuthorized(request, env) {
  const supplied = modelBearerToken(request);
  if (!supplied) return false;
  if (supplied.split(".").length === 3) {
    try {
      return await githubOidcAuthorized(supplied, env);
    } catch (error) {
      console.error("github_oidc_validation_failed", error);
      return false;
    }
  }
  if (typeof env.MODEL_UPLOAD_TOKEN !== "string" || env.MODEL_UPLOAD_TOKEN.length < 32) return false;
  return (await sha256Hex(supplied)) === (await sha256Hex(env.MODEL_UPLOAD_TOKEN));
}

async function modelCubeStorageUsage(env) {
  let cursor;
  let bytes = 0;
  let objects = 0;
  do {
    const page = await env.MODEL_CUBE.list({ prefix: `${MODEL_CUBE_KEY_PREFIX}runs/`, limit: 1000, cursor });
    for (const object of page.objects || []) {
      bytes += Number(object.size || 0);
      objects += 1;
    }
    cursor = page.truncated ? page.cursor : undefined;
  } while (cursor);
  return { bytes, objects };
}

async function modelCubePreflight(request, env, url) {
  if (!env.MODEL_CUBE) return json(request, env, { error: "model_upload_unavailable" }, 503);
  if (!(await modelUploadAuthorized(request, env))) return json(request, env, { error: "unauthorized" }, 401);
  const runBytes = Number(url.searchParams.get("run_bytes"));
  const runObjects = Number(url.searchParams.get("run_objects"));
  if (!Number.isSafeInteger(runBytes) || runBytes < 1 || runBytes > MAX_MODEL_RUN_BYTES ||
      !Number.isSafeInteger(runObjects) || runObjects < 1 || runObjects > MAX_OBJECTS_PER_MODEL_RUN) {
    return json(request, env, { error: "invalid_model_budget" }, 400);
  }
  const usage = await modelCubeStorageUsage(env);
  const projectedBytes = usage.bytes + runBytes;
  const allowed = projectedBytes <= MODEL_STORAGE_SAFETY_BYTES;
  return json(request, env, {
    ok: allowed,
    current_bytes: usage.bytes,
    current_objects: usage.objects,
    run_bytes: runBytes,
    run_objects: runObjects,
    projected_bytes: projectedBytes,
    safety_ceiling_bytes: MODEL_STORAGE_SAFETY_BYTES,
  }, allowed ? 200 : 409);
}

async function modelCubeUpload(request, env, url) {
  if (!env.MODEL_CUBE) return json(request, env, { error: "model_upload_unavailable" }, 503);
  if (!(await modelUploadAuthorized(request, env))) return json(request, env, { error: "unauthorized" }, 401);
  const relative = modelCubeRelativePath(url.pathname, MODEL_CUBE_UPLOAD_PREFIX);
  if (!relative || !modelUploadRelativePathAllowed(relative)) {
    return json(request, env, { error: "invalid_model_path" }, 400);
  }
  const contentLength = Number(request.headers.get("content-length"));
  if (Number.isFinite(contentLength) && contentLength > MAX_MODEL_UPLOAD_BYTES) {
    return json(request, env, { error: "model_object_too_large" }, 413);
  }
  const body = await request.arrayBuffer();
  if (body.byteLength > MAX_MODEL_UPLOAD_BYTES) {
    return json(request, env, { error: "model_object_too_large" }, 413);
  }

  if (relative.endsWith(".json")) {
    let document;
    try {
      document = JSON.parse(new TextDecoder().decode(body));
    } catch {
      return json(request, env, { error: "invalid_model_json" }, 400);
    }
    if (!document || typeof document !== "object" || Array.isArray(document)) {
      return json(request, env, { error: "invalid_model_json" }, 400);
    }

    const manifestMatch = /^runs\/(\d{8}T\d{6}Z)\/cube-manifest\.json$/.exec(relative);
    if (manifestMatch && !validatedModelManifest(document, manifestMatch[1])) {
      return json(request, env, { error: "invalid_model_manifest" }, 400);
    }
    if (relative === "latest.json") {
      const pointer = validatedModelPointer(document);
      if (!pointer) return json(request, env, { error: "invalid_model_pointer" }, 400);
      const manifestObject = await env.MODEL_CUBE.get(
        MODEL_CUBE_KEY_PREFIX + pointer.manifest_url,
      );
      if (!manifestObject) return json(request, env, { error: "model_manifest_missing" }, 400);
      let manifest;
      try {
        manifest = JSON.parse(await new Response(manifestObject.body).text());
      } catch {
        return json(request, env, { error: "invalid_model_manifest" }, 400);
      }
      const validated = validatedModelManifest(manifest, pointer.runId);
      if (
        !validated || validated.run_at !== pointer.run_at ||
        !sameModelShape(validated.shape, pointer.shape) ||
        JSON.stringify(validated.variables) !== JSON.stringify(pointer.variables)
      ) {
        return json(request, env, { error: "invalid_model_pointer" }, 400);
      }
    }
    if (relative.endsWith("/zarr.json") && !validZarrMetadata(document)) {
      return json(request, env, { error: "invalid_zarr_metadata" }, 400);
    }
  }

  const key = MODEL_CUBE_KEY_PREFIX + relative;
  const contentType = request.headers.get("content-type") || modelContentType(relative);
  await env.MODEL_CUBE.put(key, body, { httpMetadata: { contentType } });
  return json(request, env, { ok: true, key }, 201);
}

function githubDispatchSettings(env) {
  const owner = env.GITHUB_OWNER || "oliwertwister";
  const repository = env.GITHUB_REPOSITORY || "read-sensor";
  const workflow = env.GITHUB_WORKFLOW || "pages.yml";
  const reference = env.GITHUB_REF || "main";
  const safeComponent = /^[A-Za-z0-9_.-]{1,100}$/;
  if (
    !safeComponent.test(owner) ||
    !safeComponent.test(repository) ||
    !safeComponent.test(workflow) ||
    !safeComponent.test(reference)
  ) {
    throw new Error("invalid GitHub dispatch configuration");
  }
  if (typeof env.GITHUB_ACTIONS_TOKEN !== "string" || env.GITHUB_ACTIONS_TOKEN.length < 20) {
    throw new Error("GITHUB_ACTIONS_TOKEN is not configured");
  }
  return { owner, repository, workflow, reference };
}

async function dispatchSatelliteRefresh(env) {
  const { owner, repository, workflow, reference } = githubDispatchSettings(env);
  const endpoint = [
    "https://api.github.com/repos",
    encodeURIComponent(owner),
    encodeURIComponent(repository),
    "actions/workflows",
    encodeURIComponent(workflow),
    "dispatches",
  ].join("/");
  const response = await fetch(endpoint, {
    method: "POST",
    headers: {
      accept: "application/vnd.github+json",
      authorization: `Bearer ${env.GITHUB_ACTIONS_TOKEN}`,
      "content-type": "application/json",
      "user-agent": "read-sensor-cloudflare-scheduler/1.0",
      "x-github-api-version": GITHUB_API_VERSION,
    },
    body: JSON.stringify({
      ref: reference,
      inputs: { satellite_only: true },
    }),
  });
  if (!response.ok) {
    throw new Error(`GitHub workflow dispatch failed with HTTP ${response.status}`);
  }
  return { status: response.status };
}

export default {
  async fetch(request, env) {
    try {
      const url = new URL(request.url);

      if (request.method === "OPTIONS") {
        const headers = corsHeaders(request, env);
        if (!headers["access-control-allow-origin"]) {
          return new Response(null, { status: 403 });
        }
        return new Response(null, { status: 204, headers });
      }

      if (url.pathname === "/health" && request.method === "GET") {
        await env.DB.prepare("SELECT 1 AS ok").first();
        return json(request, env, { service: "read-sensor-api", ok: true });
      }
      if (url.pathname === "/api/v1/ingest" && request.method === "POST") {
        return await ingest(request, env);
      }
      if (url.pathname === "/api/v1/history" && request.method === "GET") {
        return await history(request, env, url);
      }
      if (url.pathname === "/api/v1/latest" && request.method === "GET") {
        return await latest(request, env, url);
      }
      if (url.pathname === "/api/v1/devices" && request.method === "GET") {
        return await devices(request, env);
      }
      if (url.pathname === MODEL_RUNS_PATH && request.method === "GET") {
        return await modelRunsManifest(request, env, url);
      }
      if (url.pathname.startsWith(MODEL_CUBE_READ_PREFIX) && (request.method === "GET" || request.method === "HEAD")) {
        return await modelCubeRead(request, env, url);
      }
      if (url.pathname === MODEL_CUBE_AUTH_CHECK && request.method === "POST") {
        return await modelUploadAuthCheck(request, env);
      }
      if (url.pathname === MODEL_CUBE_PREFLIGHT && request.method === "POST") {
        return await modelCubePreflight(request, env, url);
      }
      if (url.pathname.startsWith(MODEL_CUBE_UPLOAD_PREFIX) && request.method === "PUT") {
        return await modelCubeUpload(request, env, url);
      }
      if (url.pathname === "/api/v1/weather/aviation" && request.method === "GET") {
        return await aviationWeather(request, env, url);
      }
      if (url.pathname === "/api/v1/weather/airports" && request.method === "GET") {
        return await aviationStations(request, env, url);
      }
      if (url.pathname === "/api/v1/weather/synop" && request.method === "GET") {
        return await synopWeather(request, env, url);
      }

      return json(request, env, { error: "not_found" }, 404);
    } catch (error) {
      console.error("request_failed", error);
      return json(request, env, { error: "internal_error" }, 500);
    }
  },
  async scheduled(controller, env) {
    const cleanup = await pruneExpiredReadings(env, controller.scheduledTime);
    const result = await dispatchSatelliteRefresh(env);
    console.log(JSON.stringify({
      event: "scheduled_maintenance",
      cron: controller.cron,
      scheduled_time: new Date(controller.scheduledTime).toISOString(),
      telemetry_retention_days: retentionDays(env),
      telemetry_pruned: cleanup.changes,
      telemetry_cutoff: cleanup.cutoff,
      github_status: result.status,
    }));
  },
};
