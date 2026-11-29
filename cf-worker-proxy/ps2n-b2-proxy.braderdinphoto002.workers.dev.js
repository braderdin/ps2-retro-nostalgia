/**
 * Cloudflare Worker: PS2N Multi-Account B2 Storage Proxy (Upload, Stream & Delete)
 * Endpoint: https://ps2n-b2-proxy.braderdinphoto002.workers.dev
 *
 * Kaedah Disokong:
 * - GET / HEAD /OPTIONS : Muat turun & penstriman awam (Edge Cached + HTTP Range 206)
 * - PUT / POST          : Muat naik fail ke B2 (Wajib header X-PS2N-Proxy-Key)
 * - DELETE              : Padam fail dari B2 & Edge Cache (Wajib header X-PS2N-Proxy-Key)
 */

const authCache = {};
const uploadUrlCache = {};
const resolvedBucketIdCache = {};
let parsedAccountsCache = null;

const corsHeaders = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, HEAD, PUT, POST, DELETE, OPTIONS",
  "Access-Control-Allow-Headers": "Range, Authorization, Content-Type, If-Range, If-Match, X-PS2N-Proxy-Key, X-Bz-Content-Sha1",
  "Access-Control-Expose-Headers": "Content-Range, Content-Length, Accept-Ranges, ETag",
};

export default {
  async fetch(request, env, ctx) {
    if (request.method === "OPTIONS") {
      return new Response(null, { headers: corsHeaders });
    }

    const url = new URL(request.url);
    const pathSegments = url.pathname.split("/").filter(Boolean);

    // Semakan kesihatan asas Worker (GET / atau GET /health)
    if (pathSegments.length === 0 || (pathSegments.length === 1 && pathSegments[0] === "health")) {
      const accounts = loadAllB2Accounts(env);
      return jsonResponse(
        {
          status: "ok",
          service: "ps2n-b2-proxy",
          buckets_loaded: accounts.length,
          proxy_secret_configured: Boolean(env.PS2N_PROXY_SECRET),
        },
        200
      );
    }

    // Format URL wajib: /:bucket_identifier/:file_path
    if (pathSegments.length < 2) {
      return jsonResponse(
        { error: "Format URL tidak sah. Gunakan: /:bucket_name_atau_index/:file_path" },
        400
      );
    }

    const rawBucketIdentifier = decodeURIComponent(pathSegments[0]);
    const filePath = pathSegments.slice(1).map((s) => decodeURIComponent(s)).join("/");

    const b2Account = getB2AccountConfig(env, rawBucketIdentifier);
    if (!b2Account) {
      return jsonResponse(
        { error: `Baldi B2 '${rawBucketIdentifier}' tidak ditemui dalam konfigurasi Worker.` },
        404
      );
    }

    // Sahkan kunci keselamatan untuk operasi tulis/padam (PUT, POST, DELETE)
    if (["PUT", "POST", "DELETE"].includes(request.method)) {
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

      if (request.method === "DELETE") {
        return await handleDeleteFromB2(url, b2Account, filePath);
      }

      return jsonResponse({ error: `Kaedah HTTP ${request.method} tidak dibenarkan.` }, 405);
    } catch (err) {
      return jsonResponse({ error: `Ralat Proksi B2: ${err.message}` }, 500);
    }
  },
};

/**
 * Mengesahkan header X-PS2N-Proxy-Key atau Authorization Bearer untuk operasi tulis
 */
function verifyProxyWriteAuth(request, env) {
  const expectedSecret = (env.PS2N_PROXY_SECRET || "").trim();
  if (!expectedSecret) {
    return jsonResponse(
      { error: "Konfigurasi pelayan tidak lengkap: PS2N_PROXY_SECRET belum ditetapkan di Cloudflare Env." },
      500
    );
  }

  const headerKey = (request.headers.get("X-PS2N-Proxy-Key") || "").trim();
  const bearerHeader = (request.headers.get("Authorization") || "").trim();
  const bearerToken = bearerHeader.startsWith("Bearer ") ? bearerHeader.slice(7).trim() : "";

  if (headerKey !== expectedSecret && bearerToken !== expectedSecret) {
    return jsonResponse({ error: "Akses ditolak: Kunci keselamatan proksi tidak sah." }, 401);
  }

  return null;
}

/**
 * Mengendalikan muat turun & penstriman fail (GET / HEAD) dengan Edge Cache
 */
async function handleDownloadOrStream(request, b2Account, filePath) {
  let auth = await getB2Authorization(b2Account.keyId, b2Account.appKey);
  let b2Response = await fetchB2File(auth, b2Account.bucketName, filePath, request);

  // Auto-refresh token jika tamat tempoh awal (HTTP 401)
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
    responseHeaders.set("Cache-Control", "public, max-age=2592000, immutable");
  }

  // Tetapkan Content-Type tepat untuk media PS2 (Video Reels & Gambar)
  const cType = responseHeaders.get("Content-Type") || "";
  if (!cType || cType.includes("octet-stream") || cType.includes("x-auto")) {
    const lower = filePath.toLowerCase();
    if (lower.endsWith(".mp4")) responseHeaders.set("Content-Type", "video/mp4");
    else if (lower.endsWith(".mkv")) responseHeaders.set("Content-Type", "video/x-matroska");
    else if (lower.endsWith(".webm")) responseHeaders.set("Content-Type", "video/webm");
    else if (lower.endsWith(".jpg") || lower.endsWith(".jpeg")) responseHeaders.set("Content-Type", "image/jpeg");
    else if (lower.endsWith(".png")) responseHeaders.set("Content-Type", "image/png");
    else if (lower.endsWith(".webp")) responseHeaders.set("Content-Type", "image/webp");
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
 * Mengendalikan muat naik fail ke Backblaze B2 (PUT / POST)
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
  const incomingLength = request.headers.get("Content-Length");

  let bodyPayload;
  let contentLengthStr;

  if (incomingLength) {
    bodyPayload = request.body;
    contentLengthStr = incomingLength;
  } else {
    const buf = await request.arrayBuffer();
    bodyPayload = buf;
    contentLengthStr = String(buf.byteLength);
  }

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
    body: bodyPayload,
  });

  // Jika uploadUrl tamat tempoh atau sibuk (401/500/503) dan body boleh dibaca semula
  if ([401, 500, 503].includes(uploadRes.status) && bodyPayload instanceof ArrayBuffer) {
    delete uploadUrlCache[bucketId];
    delete authCache[b2Account.keyId];
    auth = await getB2Authorization(b2Account.keyId, b2Account.appKey);
    uploadTarget = await getB2UploadUrl(auth, bucketId);

    uploadRes = await fetch(uploadTarget.uploadUrl, {
      method: "POST",
      headers: buildUploadHeaders(uploadTarget.authorizationToken),
      body: bodyPayload,
    });
  }

  const uploadJson = await uploadRes.json().catch(() => ({}));
  if (!uploadRes.ok) {
    delete uploadUrlCache[bucketId];
    return jsonResponse(
      {
        error: "Muat naik ke Backblaze B2 gagal.",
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
 * Mengendalikan pemadaman fail di B2 & membersihkan Edge Cache Cloudflare
 */
async function handleDeleteFromB2(url, b2Account, filePath) {
  const auth = await getB2Authorization(b2Account.keyId, b2Account.appKey);
  const bucketId = await resolveBucketId(auth, b2Account);

  if (!bucketId) {
    return jsonResponse({ error: `Gagal mengesan bucketId untuk '${b2Account.bucketName}'.` }, 500);
  }

  const listRes = await fetch(`${auth.apiUrl}/b2api/v2/b2_list_file_names`, {
    method: "POST",
    headers: {
      Authorization: auth.token,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      bucketId,
      startFileName: filePath,
      maxFileCount: 1,
    }),
  });

  if (!listRes.ok) {
    return jsonResponse({ error: "Gagal menyenaraikan fail di B2 untuk pemadaman." }, listRes.status);
  }

  const listData = await listRes.json();
  const targetFile = (listData.files || []).find((f) => f.fileName === filePath);

  if (!targetFile) {
    return jsonResponse({ success: false, error: "Fail tidak ditemui di dalam baldi B2." }, 404);
  }

  const delRes = await fetch(`${auth.apiUrl}/b2api/v2/b2_delete_file_version`, {
    method: "POST",
    headers: {
      Authorization: auth.token,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      fileName: targetFile.fileName,
      fileId: targetFile.fileId,
    }),
  });

  if (!delRes.ok) {
    return jsonResponse({ error: "Gagal memadam versi fail di B2." }, delRes.status);
  }

  // Bersihkan cache Edge Cloudflare untuk URL GET fail ini
  try {
    await caches.default.delete(new Request(url.toString(), { method: "GET" }));
  } catch {
    // Abaikan jika persekitaran pratonton tidak menyokong caches.default
  }

  return jsonResponse(
    {
      success: true,
      deleted_file: targetFile.fileName,
      file_id: targetFile.fileId,
      bucket: b2Account.bucketName,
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
 * Memuatkan senarai akaun B2 daripada pemboleh ubah persekitaran Cloudflare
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
  if (env.B2_ACCOUNTS_JSON) combined = combined.concat(parsePart(env.B2_ACCOUNTS_JSON));
  if (env.B2_ACCOUNTS_JSON_V1) combined = combined.concat(parsePart(env.B2_ACCOUNTS_JSON_V1));
  if (env.B2_ACCOUNTS_JSON_V2) combined = combined.concat(parsePart(env.B2_ACCOUNTS_JSON_V2));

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