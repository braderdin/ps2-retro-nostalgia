/**
 * Cloudflare Worker: PS2ART Permanent Skraper B2 Storage Proxy (Upload, Stream & Quota Check)
 * Endpoint: https://ps2art-skraper-b2-proxy.braderdinphoto002.workers.dev
 *
 * Kaedah Disokong:
 * - GET /health                          : Semakan status & senarai baldi B2 aktif
 * - GET /bucket-usage/:bucket_identifier : Semakan saiz semasa vs had 9.0GB / 9.5GB (Wajib PS2ART_PROXY_SECRET)
 * - GET / HEAD /:bucket/:file_path       : Muat turun & penstriman awam (Edge Cached + HTTP Range 206)
 * - PUT / POST /:bucket/:file_path       : Muat naik kekal ke B2 (Wajib header X-PS2ART-Proxy-Key)
 * - DELETE                               : DISEKAT SEPENUHNYA (403 Forbidden — Arkib Kekal)
 */

const authCache = {};
const uploadUrlCache = {};
const resolvedBucketIdCache = {};
let parsedAccountsCache = null;

const WARN_LIMIT_GB = 9.0;
const HARD_STOP_LIMIT_GB = 9.5;
const WARN_LIMIT_BYTES = WARN_LIMIT_GB * 1024 * 1024 * 1024;
const HARD_STOP_LIMIT_BYTES = HARD_STOP_LIMIT_GB * 1024 * 1024 * 1024;

const corsHeaders = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, HEAD, PUT, POST, OPTIONS",
  "Access-Control-Allow-Headers":
    "Range, Authorization, Content-Type, If-Range, If-Match, X-PS2ART-Proxy-Key, X-PS2N-Proxy-Key, X-Bz-Content-Sha1",
  "Access-Control-Expose-Headers": "Content-Range, Content-Length, Accept-Ranges, ETag",
};

export default {
  async fetch(request, env, ctx) {
    if (request.method === "OPTIONS") {
      return new Response(null, { headers: corsHeaders });
    }

    const url = new URL(request.url);
    const pathSegments = url.pathname.split("/").filter(Boolean);

    // 1. Semakan kesihatan Worker (GET / atau GET /health)
    if (pathSegments.length === 0 || (pathSegments.length === 1 && pathSegments[0] === "health")) {
      const accounts = loadAllB2Accounts(env);
      return jsonResponse(
        {
          status: "ok",
          service: "ps2art-skraper-b2-proxy",
          permanent_archive_mode: true,
          delete_disabled: true,
          warn_limit_gb: WARN_LIMIT_GB,
          hard_stop_limit_gb: HARD_STOP_LIMIT_GB,
          buckets_loaded: accounts.length,
          bucket_names: accounts.map((a) => a.bucket_name),
          proxy_secret_configured: Boolean(env.PS2ART_PROXY_SECRET),
        },
        200
      );
    }

    // 2. Sekat sebarang percubaan pemadaman fail (Arkib Kekal Selamanya)
    if (request.method === "DELETE") {
      return jsonResponse(
        {
          success: false,
          error: "Mod arkib kekal aktif: Pemadaman fail (DELETE) dilumpuhkan sepenuhnya pada proksi PS2ART.",
        },
        403
      );
    }

    // 3. Semakan penggunaan storan setiap baldi (GET /bucket-usage/:bucket_identifier)
    if (
      (request.method === "GET" || request.method === "HEAD") &&
      pathSegments.length === 2 &&
      pathSegments[0] === "bucket-usage"
    ) {
      const authError = verifyProxyWriteAuth(request, env);
      if (authError) return authError;

      const rawBucketId = decodeURIComponent(pathSegments[1]);
      const b2Account = getB2AccountConfig(env, rawBucketId);
      if (!b2Account) {
        return jsonResponse(
          { error: `Baldi B2 '${rawBucketId}' tidak ditemui dalam PS2ART_B2_MULTI_ACCOUNTS.` },
          404
        );
      }

      try {
        return await handleBucketUsageCheck(b2Account);
      } catch (err) {
        return jsonResponse({ error: `Ralat semakan saiz baldi: ${err.message}` }, 500);
      }
    }

    // 4. Format laluan fail wajib: /:bucket_identifier/:file_path
    if (pathSegments.length < 2) {
      return jsonResponse(
        { error: "Format URL tidak sah. Gunakan: /:bucket_name_atau_index/:file_path" },
        400
      );
    }

    const rawBucketIdentifier = decodeURIComponent(pathSegments[0]);
    const filePath = pathSegments
      .slice(1)
      .map((s) => decodeURIComponent(s))
      .join("/");

    const b2Account = getB2AccountConfig(env, rawBucketIdentifier);
    if (!b2Account) {
      return jsonResponse(
        { error: `Baldi B2 '${rawBucketIdentifier}' tidak ditemui dalam konfigurasi Worker PS2ART.` },
        404
      );
    }

    // Sahkan kunci keselamatan untuk operasi muat naik (PUT / POST)
    if (["PUT", "POST"].includes(request.method)) {
      const authError = verifyProxyWriteAuth(request, env);
      if (authError) return authError;
    }

    try {
      if (request.method === "GET" || request.method === "HEAD") {
        return await handleDownloadOrStream(request, b2Account, filePath);
      }

      if (request.method === "PUT" || request.method === "POST") {
        return await handleUploadToB2(request, url.origin, b2Account, filePath);
      }

      return jsonResponse({ error: `Kaedah HTTP ${request.method} tidak dibenarkan.` }, 405);
    } catch (err) {
      return jsonResponse({ error: `Ralat Proksi B2 PS2ART: ${err.message}` }, 500);
    }
  },
};

/**
 * Mengesahkan header X-PS2ART-Proxy-Key atau Authorization Bearer
 */
function verifyProxyWriteAuth(request, env) {
  const expectedSecret = (env.PS2ART_PROXY_SECRET || "").trim();
  if (!expectedSecret) {
    return jsonResponse(
      { error: "Konfigurasi pelayan tidak lengkap: PS2ART_PROXY_SECRET belum ditetapkan di Cloudflare Env." },
      500
    );
  }

  const primaryHeader = (request.headers.get("X-PS2ART-Proxy-Key") || "").trim();
  const legacyHeader = (request.headers.get("X-PS2N-Proxy-Key") || "").trim();
  const bearerHeader = (request.headers.get("Authorization") || "").trim();
  const bearerToken = bearerHeader.startsWith("Bearer ") ? bearerHeader.slice(7).trim() : "";

  if (
    primaryHeader !== expectedSecret &&
    legacyHeader !== expectedSecret &&
    bearerToken !== expectedSecret
  ) {
    return jsonResponse({ error: "Akses ditolak: Kunci keselamatan proksi PS2ART tidak sah." }, 401);
  }

  return null;
}

/**
 * Mengira jumlah saiz fail semasa dalam baldi B2 berbanding had 9.0 GB & 9.5 GB
 */
async function handleBucketUsageCheck(b2Account) {
  const auth = await getB2Authorization(b2Account.keyId, b2Account.appKey);
  const bucketId = await resolveBucketId(auth, b2Account);

  if (!bucketId) {
    return jsonResponse({ error: `Gagal mengesan bucketId untuk '${b2Account.bucketName}'.` }, 500);
  }

  let totalBytes = 0;
  let fileCount = 0;
  let nextFileName = null;
  let pageGuard = 0;

  while (pageGuard < 20) {
    pageGuard += 1;
    const bodyReq = {
      bucketId,
      maxFileCount: 1000,
    };
    if (nextFileName) {
      bodyReq.startFileName = nextFileName;
    }

    const listRes = await fetch(`${auth.apiUrl}/b2api/v2/b2_list_file_names`, {
      method: "POST",
      headers: {
        Authorization: auth.token,
        "Content-Type": "application/json",
      },
      body: JSON.stringify(bodyReq),
    });

    if (!listRes.ok) {
      const errTxt = await listRes.text();
      return jsonResponse(
        { error: `Gagal menyenaraikan fail B2 (HTTP ${listRes.status}): ${errTxt.slice(0, 140)}` },
        listRes.status
      );
    }

    const data = await listRes.json();
    const files = data.files || [];
    for (const f of files) {
      totalBytes += Number(f.contentLength || 0);
      fileCount += 1;
    }

    if (!data.nextFileName) {
      break;
    }
    nextFileName = data.nextFileName;
  }

  const totalGb = Number((totalBytes / (1024 * 1024 * 1024)).toFixed(4));
  const remainingToHardStopGb = Number(
    Math.max(0, (HARD_STOP_LIMIT_BYTES - totalBytes) / (1024 * 1024 * 1024)).toFixed(4)
  );

  return jsonResponse(
    {
      success: true,
      bucket: b2Account.bucketName,
      bucket_index: b2Account.index,
      file_count: fileCount,
      total_bytes: totalBytes,
      total_gb: totalGb,
      warn_limit_gb: WARN_LIMIT_GB,
      hard_stop_limit_gb: HARD_STOP_LIMIT_GB,
      warn_9gb_reached: totalBytes >= WARN_LIMIT_BYTES,
      hard_stop_9_5gb_reached: totalBytes >= HARD_STOP_LIMIT_BYTES,
      remaining_to_hard_stop_gb: remainingToHardStopGb,
    },
    200
  );
}

/**
 * Mengendalikan muat turun & penstriman aset PS2 (GET / HEAD) dengan Edge Cache kekal
 */
async function handleDownloadOrStream(request, b2Account, filePath) {
  let auth = await getB2Authorization(b2Account.keyId, b2Account.appKey);
  let b2Response = await fetchB2File(auth, b2Account.bucketName, filePath, request);

  if (b2Response.status === 401) {
    delete authCache[b2Account.keyId];
    auth = await getB2Authorization(b2Account.keyId, b2Account.appKey);
    b2Response = await fetchB2File(auth, b2Account.bucketName, filePath, request);
  }

  const responseHeaders = new Headers(b2Response.headers);
  for (const [key, value] of Object.entries(corsHeaders)) {
    responseHeaders.set(key, value);
  }

  if (b2Response.ok || b2Response.status === 206) {
    responseHeaders.set("Accept-Ranges", "bytes");
    responseHeaders.set("Cache-Control", "public, max-age=31536000, immutable");
  }

  const cType = responseHeaders.get("Content-Type") || "";
  if (!cType || cType.includes("octet-stream") || cType.includes("x-auto")) {
    const lower = filePath.toLowerCase();
    if (lower.endsWith(".mp4")) responseHeaders.set("Content-Type", "video/mp4");
    else if (lower.endsWith(".mkv")) responseHeaders.set("Content-Type", "video/x-matroska");
    else if (lower.endsWith(".webm")) responseHeaders.set("Content-Type", "video/webm");
    else if (lower.endsWith(".jpg") || lower.endsWith(".jpeg")) responseHeaders.set("Content-Type", "image/jpeg");
    else if (lower.endsWith(".png")) responseHeaders.set("Content-Type", "image/png");
    else if (lower.endsWith(".webp")) responseHeaders.set("Content-Type", "image/webp");
    else if (lower.endsWith(".xml")) responseHeaders.set("Content-Type", "application/xml; charset=utf-8");
    else if (lower.endsWith(".json")) responseHeaders.set("Content-Type", "application/json; charset=utf-8");
  }

  return new Response(b2Response.body, {
    status: b2Response.status,
    statusText: b2Response.statusText,
    headers: responseHeaders,
  });
}

async function fetchB2File(auth, bucketName, filePath, incomingRequest) {
  const forwardHeaders = new Headers();
  forwardHeaders.set("Authorization", auth.token);

  for (const h of ["Range", "If-Range", "If-Match", "If-None-Match"]) {
    const val = incomingRequest.headers.get(h);
    if (val) forwardHeaders.set(h, val);
  }

  const encodedPath = encodeB2Path(filePath);
  const b2DownloadUrl = `${auth.downloadUrl}/file/${bucketName}/${encodedPath}`;

  return await fetch(b2DownloadUrl, {
    method: incomingRequest.method,
    headers: forwardHeaders,
    cf: {
      cacheEverything: true,
      cacheTtl: 86400,
    },
  });
}

/**
 * Mengendalikan muat naik aset Skraper PS2 ke Backblaze B2 (PUT / POST)
 */
async function handleUploadToB2(request, originUrl, b2Account, filePath) {
  let auth = await getB2Authorization(b2Account.keyId, b2Account.appKey);
  const bucketId = await resolveBucketId(auth, b2Account);

  if (!bucketId) {
    return jsonResponse({ error: `Gagal mengesan bucketId untuk '${b2Account.bucketName}'.` }, 500);
  }

  let uploadTarget = await getB2UploadUrl(auth, bucketId);
  const encodedFileName = encodeB2Path(filePath);
  const contentType = request.headers.get("Content-Type") || "b2/x-auto";
  const contentSha1 = request.headers.get("X-Bz-Content-Sha1") || "do_not_verify";

  // Baca payload sebagai ArrayBuffer supaya retry selamat jika uploadUrl tamat tempoh
  const buf = await request.arrayBuffer();
  const contentLengthStr = String(buf.byteLength);

  const buildUploadHeaders = (token) => ({
    Authorization: token,
    "X-Bz-File-Name": encodedFileName,
    "Content-Type": contentType,
    "Content-Length": contentLengthStr,
    "X-Bz-Content-Sha1": contentSha1,
  });

  let uploadRes = await fetch(uploadTarget.uploadUrl, {
    method: "POST",
    headers: buildUploadHeaders(uploadTarget.authorizationToken),
    body: buf,
  });

  if ([401, 500, 503].includes(uploadRes.status)) {
    delete uploadUrlCache[bucketId];
    delete authCache[b2Account.keyId];
    auth = await getB2Authorization(b2Account.keyId, b2Account.appKey);
    uploadTarget = await getB2UploadUrl(auth, bucketId);

    uploadRes = await fetch(uploadTarget.uploadUrl, {
      method: "POST",
      headers: buildUploadHeaders(uploadTarget.authorizationToken),
      body: buf,
    });
  }

  const uploadJson = await uploadRes.json().catch(() => ({}));
  if (!uploadRes.ok) {
    delete uploadUrlCache[bucketId];
    return jsonResponse(
      {
        error: "Muat naik ke Backblaze B2 PS2ART gagal.",
        b2_status: uploadRes.status,
        b2_details: uploadJson,
      },
      uploadRes.status
    );
  }

  const publicProxyUrl = `${originUrl}/${b2Account.bucketName}/${encodedFileName}`;

  return jsonResponse(
    {
      success: true,
      permanent: true,
      bucket: b2Account.bucketName,
      bucket_index: b2Account.index,
      file_path: filePath,
      file_id: uploadJson.fileId || "",
      size_bytes: uploadJson.contentLength || Number(contentLengthStr),
      content_type: uploadJson.contentType || contentType,
      proxy_url: publicProxyUrl,
    },
    200
  );
}

/**
 * Mengenkod laluan fail mengikut piawaian B2 sambil mengekalkan pemisah '/'
 */
function encodeB2Path(filePath) {
  return filePath
    .replace(/^\/+/, "")
    .split("/")
    .map((segment) => encodeURIComponent(segment))
    .join("/");
}

/**
 * Memuatkan 10+ akaun B2 daripada pemboleh ubah persekitaran Cloudflare Worker PS2ART
 */
function loadAllB2Accounts(env) {
  if (parsedAccountsCache) return parsedAccountsCache;

  const parsePart = (val) => {
    if (!val) return [];
    try {
      const parsed = typeof val === "string" ? JSON.parse(val) : val;
      return Array.isArray(parsed) ? parsed : [];
    } catch {
      return [];
    }
  };

  let combined = [];
  if (env.PS2ART_B2_MULTI_ACCOUNTS) {
    combined = combined.concat(parsePart(env.PS2ART_B2_MULTI_ACCOUNTS));
  }
  if (env.PS2ART_B2_MULTI_ACCOUNTS_V1) {
    combined = combined.concat(parsePart(env.PS2ART_B2_MULTI_ACCOUNTS_V1));
  }
  if (env.PS2ART_B2_MULTI_ACCOUNTS_V2) {
    combined = combined.concat(parsePart(env.PS2ART_B2_MULTI_ACCOUNTS_V2));
  }
  if (env.PS2ART_B2_MULTI_ACCOUNTS_V3) {
    combined = combined.concat(parsePart(env.PS2ART_B2_MULTI_ACCOUNTS_V3));
  }

  parsedAccountsCache = combined;
  return parsedAccountsCache;
}

function getB2AccountConfig(env, bucketIdentifier) {
  const target = (bucketIdentifier || "").toLowerCase().trim();
  const accounts = loadAllB2Accounts(env);

  for (const acc of accounts) {
    const bName = (acc.bucket_name || "").toLowerCase();
    const idxStr = String(acc.index || "");

    if (bName === target || idxStr === target) {
      return {
        index: acc.index,
        keyId: acc.key_id,
        appKey: acc.app_key,
        bucketName: acc.bucket_name,
        bucketId: acc.bucket_id || "",
      };
    }
  }
  return null;
}

/**
 * Autentikasi sesi B2 (Cache memori 12 jam)
 */
async function getB2Authorization(keyId, appKey) {
  const now = Date.now();
  if (authCache[keyId] && authCache[keyId].expiresAt > now) {
    return authCache[keyId];
  }

  const credentials = btoa(`${keyId}:${appKey}`);
  const res = await fetch("https://api.backblazeb2.com/b2api/v2/b2_authorize_account", {
    headers: { Authorization: `Basic ${credentials}` },
  });

  if (!res.ok) {
    throw new Error(`Autorisasi B2 Gagal (HTTP ${res.status})`);
  }

  const data = await res.json();
  const authData = {
    token: data.authorizationToken,
    apiUrl: data.apiUrl,
    downloadUrl: data.downloadUrl,
    accountId: data.accountId,
    expiresAt: now + 12 * 60 * 60 * 1000,
  };

  authCache[keyId] = authData;
  return authData;
}

/**
 * Mengesan bucketId jika tidak dibekalkan di dalam JSON
 */
async function resolveBucketId(auth, b2Account) {
  if (b2Account.bucketId) return b2Account.bucketId;
  if (resolvedBucketIdCache[b2Account.bucketName]) {
    return resolvedBucketIdCache[b2Account.bucketName];
  }

  const res = await fetch(`${auth.apiUrl}/b2api/v2/b2_list_buckets`, {
    method: "POST",
    headers: {
      Authorization: auth.token,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      accountId: auth.accountId,
      bucketName: b2Account.bucketName,
    }),
  });

  if (!res.ok) return "";
  const data = await res.json();
  const found = (data.buckets || []).find((b) => b.bucketName === b2Account.bucketName);
  if (found && found.bucketId) {
    resolvedBucketIdCache[b2Account.bucketName] = found.bucketId;
    return found.bucketId;
  }
  return "";
}

/**
 * Mendapatkan URL muat naik B2 bagi setiap bucket (Cache memori 12 jam)
 */
async function getB2UploadUrl(auth, bucketId) {
  const now = Date.now();
  if (uploadUrlCache[bucketId] && uploadUrlCache[bucketId].expiresAt > now) {
    return uploadUrlCache[bucketId];
  }

  const res = await fetch(`${auth.apiUrl}/b2api/v2/b2_get_upload_url`, {
    method: "POST",
    headers: {
      Authorization: auth.token,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ bucketId }),
  });

  if (!res.ok) {
    throw new Error(`Gagal mendapatkan B2 Upload URL (HTTP ${res.status})`);
  }

  const data = await res.json();
  const uploadData = {
    uploadUrl: data.uploadUrl,
    authorizationToken: data.authorizationToken,
    expiresAt: now + 12 * 60 * 60 * 1000,
  };

  uploadUrlCache[bucketId] = uploadData;
  return uploadData;
}

function jsonResponse(payload, status = 200) {
  const headers = new Headers(corsHeaders);
  headers.set("Content-Type", "application/json; charset=utf-8");
  return new Response(JSON.stringify(payload, null, 2), { status, headers });
}