// worker.js
// Root / -> usage JSON
// GET /info?vehicle=AP05CU6219 -> lookup
// Chass API response cached for 24h (Cache API)
// Vahan API called directly (no proxy)

const PROXIES = [
  "31.59.20.176:6754:bbpsdjvy:229lu1zbkyws",
  "45.38.107.97:6014:bbpsdjvy:229lu1zbkyws",
  "198.105.121.200:6462:bbpsdjvy:229lu1zbkyws",
  "64.137.96.74:6641:bbpsdjvy:229lu1zbkyws",
  "198.23.243.226:6361:bbpsdjvy:229lu1zbkyws",
  "38.154.185.97:6370:bbpsdjvy:229lu1zbkyws",
  "84.247.60.125:6095:bbpsdjvy:229lu1zbkyws",
  "142.111.67.146:5611:bbpsdjvy:229lu1zbkyws",
  "191.96.254.138:6185:bbpsdjvy:229lu1zbkyws",
  "31.58.9.4:6077:bbpsdjvy:229lu1zbkyws"
].map(p => {
  const [host, port, user, pass] = p.split(':');
  return `http://${user}:${pass}@${host}:${port}`;
});

let idx = 0;

const SMC_TARGET = 'https://www.smcinsurance.com/central/centralcall/CallReqWithHeader';
const RETRY_DELAYS = [2000, 2000, 5000]; // 2s, 2s, 5s
const CACHE_TTL = 86400; // 24 hours in seconds

const SMC_HEADERS = {
  'User-Agent': 'Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Mobile Safari/537.36',
  'Content-Type': 'application/json',
  'sec-ch-ua-platform': '"Android"',
  'sec-ch-ua': '"Chromium";v="148", "Google Chrome";v="148", "Not/A)Brand";v="99"',
  'dnt': '1',
  'sec-ch-ua-mobile': '?1',
  'origin': 'https://www.smcinsurance.com',
  'sec-fetch-site': 'same-origin',
  'sec-fetch-mode': 'cors',
  'sec-fetch-dest': 'empty',
  'referer': 'https://www.smcinsurance.com/',
  'accept-language': 'en-GB,en;q=0.9,hi;q=0.8',
  'priority': 'u=1, i',
  'Cookie': '_gcl_au=1.1.497317222.1777187703; _ga=GA1.2.161824049.1777187703; _gid=GA1.2.274183122.1777187703; MCBC=ijGCttb1qfpoVBbVRO78e6Toy%2Bna9L2Saz%2BtVVIeqNw%3D%3A13be30f58269d093a7ebd623441b65eba8fcfafb1a6120604793559a350ecff7'
};

// Vahan API — called directly (no proxy)
const VAHAN_TARGET = 'https://veh2num-75ef.getvoroa.com/api/lookup';
const VAHAN_TIMEOUT = 30000;

const CORS = {
  'Content-Type': 'application/json',
  'Access-Control-Allow-Origin': '*'
};

const POOL = PROXIES.slice().sort(() => Math.random() - 0.5);

function pick(n) {
  const out = [];
  for (let i = 0; i < n; i++) out.push(POOL[(idx + i) % POOL.length]);
  idx = (idx + n) % POOL.length;
  return out;
}

async function race(target, options, proxies, signal) {
  const attempts = proxies.map(proxy =>
    fetch(target, { ...options, signal, proxy })
      .then(r => (r.ok ? r : Promise.reject('HTTP ' + r.status)))
  );
  return Promise.any(attempts);
}

// --------------------------------------------------------------------------
// entrypoint
// --------------------------------------------------------------------------

addEventListener('fetch', event => {
  event.respondWith(handle(event.request, event));
});

async function handle(request, event) {
  const t0 = Date.now();
  const url = new URL(request.url);
  const path = url.pathname;

  if (request.method === 'OPTIONS') {
    return new Response(null, {
      status: 204,
      headers: {
        'Access-Control-Allow-Origin': '*',
        'Access-Control-Allow-Methods': 'GET, OPTIONS',
        'Access-Control-Allow-Headers': 'Content-Type'
      }
    });
  }

  if (path === '/' || path === '') {
    return jsonResponse(USAGE);
  }

  if (path === '/healthz') {
    return jsonResponse({ ok: true });
  }

  if (path !== '/info') {
    return jsonResponse(
      { success: false, error: 'not found', time_taken: elapsed(t0) },
      404
    );
  }

  let vehicle = url.searchParams.get('vehicle');

  if (!vehicle) {
    return jsonResponse(
      {
        success: false,
        error: 'vehicle parameter required',
        time_taken: elapsed(t0)
      },
      400
    );
  }

  vehicle = clean(vehicle);

  if (vehicle.length < 6 || vehicle.length > 12) {
    return jsonResponse(
      {
        success: false,
        error: 'invalid vehicle_number (6-12 chars)',
        vehicle: vehicle || null,
        time_taken: elapsed(t0)
      },
      400
    );
  }

  // ---- Step 1: Chassis + owner (cached 24h) ----
  const smc = await fetchSmcChassisCached(vehicle, event);

  if (!smc.ok || !smc.chassis) {
    return jsonResponse({
      success: true,
      vehicle,
      mobile: 'Unknown',
      owner: 'Unknown',
      time_taken: elapsed(t0)
    });
  }

  // ---- Step 2: Vahan mobile (direct, no proxy) ----
  const mobile = await fetchVahanMobileDirect(vehicle, smc.chassis);

  if (!mobile) {
    return jsonResponse({
      success: true,
      vehicle,
      mobile: 'no mobile found',
      owner: smc.owner || 'Unknown',
      time_taken: elapsed(t0)
    });
  }

  return jsonResponse({
    success: true,
    vehicle,
    mobile,
    owner: smc.owner || 'Unknown',
    time_taken: elapsed(t0)
  });
}

// --------------------------------------------------------------------------
// Cache API for chassis (24h)
// --------------------------------------------------------------------------

async function fetchSmcChassisCached(vehicle, event) {
  const cacheKey = new Request(
    `https://chass-cache.local/info?vehicle=${encodeURIComponent(vehicle)}`,
    { method: 'GET' }
  );

  // 1. cache lookup
  try {
    const cache = caches.default;
    const cached = await cache.match(cacheKey);
    if (cached) {
      const data = await cached.json();
      // validate cached data
      if (data && data.ok && data.chassis) {
        return data;
      }
    }
  } catch {
    // cache miss / error — continue
  }

  // 2. live fetch
  const fresh = await fetchSmcChassis(vehicle);

  // 3. store in cache if success (24h)
  if (fresh.ok && fresh.chassis) {
    const toCache = { ok: true, chassis: fresh.chassis, owner: fresh.owner };
    try {
      const cache = caches.default;
      const response = new Response(JSON.stringify(toCache), {
        headers: {
          'Content-Type': 'application/json',
          'Cache-Control': `public, max-age=${CACHE_TTL}`
        }
      });
      event.waitUntil(cache.put(cacheKey, response));
    } catch {
      // cache write failed — non-fatal
    }
  }

  return fresh;
}

// --------------------------------------------------------------------------
// SMC chassis — retry 2s -> 2s -> 5s
// --------------------------------------------------------------------------

async function fetchSmcChassis(vehicle) {
  const body = JSON.stringify({
    URL: 'GetVaahanDetailsByVehicleNo',
    Props: [vehicle],
    Token: ''
  });

  for (let i = 0; i < RETRY_DELAYS.length; i++) {
    const timeoutMs = RETRY_DELAYS[i];
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), timeoutMs);

    try {
      const res = await race(
        SMC_TARGET,
        { method: 'POST', headers: SMC_HEADERS, body },
        pick(4),
        ctrl.signal
      );
      clearTimeout(timer);

      const data = await res.json();
      const chassis = extractChassis(data);
      const owner = extractOwner(data);

      if (chassis) {
        return { ok: true, chassis, owner };
      }
    } catch {
      clearTimeout(timer);
    }
  }

  return { ok: false, chassis: null, owner: null };
}

// --------------------------------------------------------------------------
// Vahan mobile — direct call, NO proxy
// --------------------------------------------------------------------------

async function fetchVahanMobileDirect(vehicle, chassis) {
  const chassisLast5 = chassis.slice(-5);
  const body = JSON.stringify({
    vehicle_number: vehicle,
    chassis: chassisLast5
  });

  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), VAHAN_TIMEOUT);

  try {
    const res = await fetch(VAHAN_TARGET, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body,
      signal: ctrl.signal
    });
    clearTimeout(timer);

    if (!res.ok) return null;

    const data = await res.json();
    if (data.found && data.mobile && data.mobile !== 'Not Found') {
      return String(data.mobile);
    }
  } catch {
    clearTimeout(timer);
  }

  return null;
}

// --------------------------------------------------------------------------
// extract helpers
// --------------------------------------------------------------------------

function extractChassis(data) {
  if (!data) return null;

  const candidates = [
    data.chassis, data.Chassis, data.chassisNumber, data.ChassisNumber,
    data.vehicleChassis, data.ChasisNo, data.chasis_no
  ];

  if (data.response) {
    candidates.push(
      data.response.chassis, data.response.Chassis,
      data.response.chassisNumber, data.response.ChasisNo
    );
  }

  if (Array.isArray(data.Data) && data.Data[0]) {
    candidates.push(
      data.Data[0].chassis, data.Data[0].Chassis,
      data.Data[0].chassisNumber, data.Data[0].ChasisNo
    );
  }

  for (const c of candidates) {
    if (c && typeof c === 'string' && c.length >= 5) return c;
  }

  const str = JSON.stringify(data);
  const m =
    str.match(/"chassis"\s*:\s*"([^"]+)"/i) ||
    str.match(/"chasis[a-z_]*"\s*:\s*"([^"]+)"/i);
  return m ? m[1] : null;
}

function extractOwner(data) {
  if (!data) return null;

  const candidates = [
    data.owner, data.Owner, data.ownerName, data.OwnerName, data.owner_name
  ];

  if (data.response) {
    candidates.push(
      data.response.owner, data.response.Owner, data.response.ownerName
    );
  }

  if (Array.isArray(data.Data) && data.Data[0]) {
    candidates.push(
      data.Data[0].owner, data.Data[0].Owner, data.Data[0].ownerName
    );
  }

  for (const c of candidates) {
    if (c && typeof c === 'string') return c;
  }

  const str = JSON.stringify(data);
  const m = str.match(/"owner(?:name)?"\s*:\s*"([^"]+)"/i);
  return m ? m[1] : null;
}

// --------------------------------------------------------------------------
// helpers
// --------------------------------------------------------------------------

function elapsed(t0) {
  return ((Date.now() - t0) / 1000).toFixed(3) + 's';
}

function clean(s) {
  return String(s || '').replace(/[^A-Za-z0-9]/g, '').toUpperCase();
}

function jsonResponse(obj, status = 200) {
  return new Response(JSON.stringify(obj, null, 2), {
    status,
    headers: { 'Content-Type': 'application/json', ...CORS }
  });
}

// --------------------------------------------------------------------------
// root usage
// --------------------------------------------------------------------------

const USAGE = {
  name: "RC to Number API",
  usage: "/info?vehicle=AP05CU6219",
  developer: "@telugu_epic"
};