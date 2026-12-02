// ============================================================================
// TETAPAN UTAMA (UBAH BAHAGIAN INI SAHAJA UNTUK WORKFLOW LAIN)
// ============================================================================
const CONFIG = {
  OWNER: "braderdin",
  REPO: "ps2-retro-nostalgia",
  WORKFLOW_FILE: "X20_fb_retro_story_poster.yml",
  BRANCH: "main",
  MAX_RETRIES: 3, // Bilangan cubaan semula serta-merta jika GitHub API ralat sementara
};

// Jadual Trigger dalam Waktu Malaysia (MYT / UTC+8) - Format "HH:MM" (24 jam)
const JADUAL_MYT = {
  1: ["08:45", "18:45"], // Isnin
  2: ["09:45", "19:45"], // Selasa
  3: ["10:45", "20:45"], // Rabu
  4: ["11:45", "21:45"], // Khamis
  5: ["10:45", "22:45"], // Jumaat
  6: ["14:45", "21:45"], // Sabtu
  0: ["15:45", "22:45"], // Ahad
};

const NAMA_HARI = ["Ahad", "Isnin", "Selasa", "Rabu", "Khamis", "Jumaat", "Sabtu"];
const MYT_OFFSET_MS = 8 * 60 * 60 * 1000;

// ============================================================================
// ENJIN PENJADUAL, SEMAKAN ANTI-TERLEPAS & AUTO-RETRY (TIDAK PERLU UBAH)
// ============================================================================
const tidur = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

export default {
  async scheduled(event, env, ctx) {
    if (!env.GH_PAT) {
      console.error("[ERROR] Environment Variable 'GH_PAT' belum ditetapkan!");
      return;
    }

    // 1. Kira waktu semasa dalam MYT (UTC+8)
    const nowMs = event.scheduledTime || Date.now();
    const mytNow = new Date(nowMs + MYT_OFFSET_MS);
    const hariIndex = mytNow.getUTCDay();
    const jamMyt = String(mytNow.getUTCHours()).padStart(2, "0");
    const minitMyt = String(mytNow.getUTCMinutes()).padStart(2, "0");
    const masaSemasa = `${jamMyt}:${minitMyt}`;

    const senaraiWaktuHariIni = JADUAL_MYT[hariIndex] || [];
    if (senaraiWaktuHariIni.length === 0) {
      console.log(`[SKIP] Tiada jadual untuk hari ${NAMA_HARI[hariIndex]}.`);
      return;
    }

    // 2. Tukar setiap slot waktu MYT hari ini kepada timestamp UTC sebenar
    const mytMidnightShifted = Date.UTC(
      mytNow.getUTCFullYear(),
      mytNow.getUTCMonth(),
      mytNow.getUTCDate(),
      0,
      0,
      0
    );

    const slotTimestamps = senaraiWaktuHariIni
      .map((masaStr) => {
        const [hh, mm] = masaStr.split(":").map(Number);
        return {
          label: masaStr,
          utcMs: mytMidnightShifted + (hh * 60 + mm) * 60 * 1000 - MYT_OFFSET_MS,
        };
      })
      .sort((a, b) => a.utcMs - b.utcMs);

    // Semak berapa banyak slot hari ini yang sudah tiba masanya (toleransi awal 2 minit)
    const slotSepatutnya = slotTimestamps.filter(
      (slot) => nowMs + 2 * 60 * 1000 >= slot.utcMs
    );

    if (slotSepatutnya.length === 0) {
      console.log(
        `[SKIP] ${NAMA_HARI[hariIndex]} ${masaSemasa} MYT - Belum masuk waktu slot pertama (${slotTimestamps[0].label} MYT).`
      );
      return;
    }

    const headers = {
      Authorization: `Bearer ${env.GH_PAT}`,
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
      "User-Agent": "Cloudflare-Worker-CronTrigger",
    };

    // 3. Semak rekod larian sebenar di GitHub Actions hari ini (Anti-Terlepas / Catch-Up)
    const batasMulaUtcMs = slotTimestamps[0].utcMs - 5 * 60 * 1000;
    const runsUrl = `https://api.github.com/repos/${CONFIG.OWNER}/${CONFIG.REPO}/actions/workflows/${CONFIG.WORKFLOW_FILE}/runs?per_page=10`;

    let jumlahRunHariIni = 0;
    try {
      const checkRes = await fetch(runsUrl, { method: "GET", headers });
      if (checkRes.ok) {
        const data = await checkRes.json();
        const runsValid = (data.workflow_runs || []).filter((run) => {
          const createdMs = new Date(run.created_at).getTime();
          const bukanBatal =
            run.conclusion !== "cancelled" && run.conclusion !== "startup_failure";
          return createdMs >= batasMulaUtcMs && bukanBatal;
        });
        jumlahRunHariIni = runsValid.length;
      } else {
        console.warn(`[AMARAN] Gagal semak sejarah run (${checkRes.status}), semak padanan waktu tepat.`);
        const padanTepat = slotTimestamps.some(
          (s) => Math.abs(nowMs - s.utcMs) <= 2 * 60 * 1000
        );
        if (!padanTepat) return;
        jumlahRunHariIni = slotSepatutnya.length - 1;
      }
    } catch (err) {
      console.warn(`[AMARAN] Ralat rangkaian semasa semak run: ${err.message}`);
      const padanTepat = slotTimestamps.some(
        (s) => Math.abs(nowMs - s.utcMs) <= 2 * 60 * 1000
      );
      if (!padanTepat) return;
      jumlahRunHariIni = slotSepatutnya.length - 1;
    }

    // 4. Jika jumlah run di GitHub sudah cukup untuk slot setakat jam ini, berhenti
    if (jumlahRunHariIni >= slotSepatutnya.length) {
      console.log(
        `[OK] ${NAMA_HARI[hariIndex]} ${masaSemasa} MYT - Sudah lengkap (${jumlahRunHariIni}/${slotSepatutnya.length} trigger hari ini).`
      );
      return;
    }

    // 5. Trigger GitHub Actions dengan Auto-Retry
    const jenisTrigger =
      jumlahRunHariIni < slotSepatutnya.length - 1 ? "CATCH-UP TERLEPAS" : "JADUAL / CATCH-UP";
    const dispatchUrl = `https://api.github.com/repos/${CONFIG.OWNER}/${CONFIG.REPO}/actions/workflows/${CONFIG.WORKFLOW_FILE}/dispatches`;

    for (let cubaan = 1; cubaan <= CONFIG.MAX_RETRIES; cubaan++) {
      try {
        const res = await fetch(dispatchUrl, {
          method: "POST",
          headers,
          body: JSON.stringify({ ref: CONFIG.BRANCH }),
        });

        if (res.ok) {
          console.log(
            `[BERJAYA - ${jenisTrigger}] ${NAMA_HARI[hariIndex]} ${masaSemasa} MYT -> Trigger ke-${jumlahRunHariIni + 1}/${slotSepatutnya.length} untuk ${CONFIG.WORKFLOW_FILE}`
          );
          return;
        }

        const errText = await res.text();
        console.error(`[CUBAAN ${cubaan}/${CONFIG.MAX_RETRIES} GAGAL ${res.status}] ${errText}`);

        // Hentikan retry jika ralat tetapan kekal (token salah / fail tiada)
        if ([401, 403, 404, 422].includes(res.status)) {
          break;
        }
      } catch (err) {
        console.error(`[CUBAAN ${cubaan}/${CONFIG.MAX_RETRIES} ERROR] ${err.message}`);
      }

      if (cubaan < CONFIG.MAX_RETRIES) {
        await tidur(2000 * cubaan); // Tunggu 2s, kemudian 4s sebelum cuba semula
      }
    }

    console.error(
      `[RALAT KRITIKAL] Semua ${CONFIG.MAX_RETRIES} cubaan gagal pada ${masaSemasa} MYT. Sistem akan cuba catch-up semula pada jam berikutnya.`
    );
  },
};