const MAX_AGE_MS = 30 * 60 * 1000;
const SLOT_OFFSET_MS = 17 * 60 * 1000;

function scheduledSlot(rawTime) {
  if (!Number.isSafeInteger(rawTime) || rawTime <= 0) {
    throw new Error("Invalid scheduled time");
  }
  // Cloudflare documents milliseconds. Its production event log also shows
  // second-resolution values. Either can include an offset from the cron minute.
  const scheduledMs = rawTime < 10_000_000_000 ? rawTime * 1000 : rawTime;
  const minuteBoundary = Math.floor((scheduledMs - SLOT_OFFSET_MS) / MAX_AGE_MS);
  const slot = new Date(minuteBoundary * MAX_AGE_MS + SLOT_OFFSET_MS);
  const hour = slot.getUTCHours();
  if (!Number.isFinite(hour) || (hour >= 16 && hour < 23)) {
    throw new Error("Invalid scheduled time");
  }
  return slot;
}

function workflowEndpoint(repository) {
  if (!/^[A-Za-z0-9-]+\/[A-Za-z0-9_.-]+$/.test(repository ?? "")) {
    throw new Error("Invalid GitHub repository");
  }
  return `https://api.github.com/repos/${repository}/actions/workflows/insight.yml/dispatches`;
}

export default {
  async scheduled(controller, env) {
    const slot = scheduledSlot(controller.scheduledTime);
    const age = Date.now() - slot.getTime();
    if (age < 0 || age >= MAX_AGE_MS) {
      console.warn("Scheduled time outside the current sampling window", slot.toISOString());
      return;
    }
    if (!env.GITHUB_DISPATCH_TOKEN || !env.GITHUB_REF) {
      throw new Error("Missing GitHub dispatch configuration");
    }
    const endpoint = workflowEndpoint(env.GITHUB_REPOSITORY);
    let response;
    try {
      response = await fetch(endpoint, {
        method: "POST",
        headers: {
          Accept: "application/vnd.github+json",
          Authorization: `Bearer ${env.GITHUB_DISPATCH_TOKEN}`,
          "Content-Type": "application/json",
          "User-Agent": "glados-insight-scheduler",
          "X-GitHub-Api-Version": "2026-03-10",
        },
        body: JSON.stringify({
          ref: env.GITHUB_REF,
          inputs: { mode: "monitor", cron_slot: String(slot.getTime() / 1000) },
        }),
        // Workers supports manual redirects on all compatibility dates.
        // A redirect reaches the status check below and is never followed.
        redirect: "manual",
        signal: AbortSignal.timeout(12000),
      });
    } catch {
      throw new Error("GitHub dispatch response unavailable");
    }
    if (response.status !== 200) {
      throw new Error(`GitHub dispatch returned HTTP ${response.status}`);
    }
    const data = await response.json().catch(() => null);
    if (!Number.isSafeInteger(data?.workflow_run_id) || data.workflow_run_id <= 0) {
      throw new Error("GitHub dispatch response missing run ID");
    }
    console.info("GitHub dispatch accepted", slot.toISOString(), data.workflow_run_id);
  },
};
