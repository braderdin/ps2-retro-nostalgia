export default {
  async scheduled(event, env, ctx) {
    // Tetapan Repository GitHub
    const OWNER = "braderdin";
    const REPO = "Sembang-PC-Tech-Bot";
    
    // NAMA FAIL WORKFLOW KORANG (Contoh: main.yml / health-check.yml / production-cron-heartbeat.yml)
    // Sila semak nama fail .yml korang di dalam folder .github/workflows/
    const WORKFLOW_FILE = "auto_post_lazada_feed.yml"; 

    const url = `https://api.github.com/repos/${OWNER}/${REPO}/actions/workflows/${WORKFLOW_FILE}/dispatches`;

    try {
      const response = await fetch(url, {
        method: "POST",
        headers: {
          "Authorization": `Bearer ${env.GH_PAT}`, // Token dari Environment Variable
          "Accept": "application/vnd.github+json",
          "User-Agent": "Cloudflare-Worker-CronTrigger",
        },
        body: JSON.stringify({
          ref: "main", // Branch projek korang
        }),
      });

      if (response.ok) {
        console.log("BERJAYA: GitHub Action telah ditrigger!");
      } else {
        const errText = await response.text();
        console.error(`GAGAL (${response.status}): ${errText}`);
      }
    } catch (err) {
      console.error(`ERROR: ${err.message}`);
    }
  },
};