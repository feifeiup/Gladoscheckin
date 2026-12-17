import assert from "node:assert/strict";
import test from "node:test";
import worker from "./worker.mjs";

const controller = { scheduledTime: Date.parse("2026-12-17T03:17:00Z") };
const env = {
  GITHUB_DISPATCH_TOKEN: "placeholder",
  GITHUB_REPOSITORY: "owner/repo",
  GITHUB_REF: "master",
};

test("dispatches the exact slot once and accepts the run ID", async (t) => {
  t.mock.method(Date, "now", () => controller.scheduledTime + 300);
  const request = t.mock.method(globalThis, "fetch", async (url, options) => {
    assert.equal(url, "https://api.github.com/repos/owner/repo/actions/workflows/insight.yml/dispatches");
    assert.equal(options.method, "POST");
    assert.equal(options.headers.Authorization, "Bearer placeholder");
    assert.equal(options.redirect, "manual");
    assert.deepEqual(JSON.parse(options.body), {
      ref: "master",
      inputs: { mode: "monitor", cron_slot: String(controller.scheduledTime / 1000) },
    });
    return Response.json({ workflow_run_id: 123 });
  });
  await worker.scheduled(controller, env);
  assert.equal(request.mock.callCount(), 1);
});

test("invalid, stale and unconfigured events never dispatch", async (t) => {
  t.mock.method(Date, "now", () => controller.scheduledTime);
  const request = t.mock.method(globalThis, "fetch");
  const previousSlot = { scheduledTime: controller.scheduledTime - 30 * 60 * 1000 };
  await worker.scheduled(previousSlot, env);
  await assert.rejects(worker.scheduled({ scheduledTime: NaN }, env),
                       /Invalid scheduled time/);
  await assert.rejects(worker.scheduled({ scheduledTime: Date.parse("2026-12-17T16:17:00Z") }, env),
                       /Invalid scheduled time/);
  await assert.rejects(worker.scheduled(controller, { ...env, GITHUB_DISPATCH_TOKEN: "" }),
                       /Missing GitHub dispatch configuration/);
  assert.equal(request.mock.callCount(), 0);
});

test("normalizes the production timestamp in seconds and delayed milliseconds", async (t) => {
  const slot = Date.parse("2026-12-17T05:17:00Z");
  const observed = 1_797_484_638;
  const delayed = slot + 74_172;
  t.mock.method(Date, "now", () => delayed + 1000);
  const request = t.mock.method(globalThis, "fetch", async (_url, options) => {
    assert.equal(JSON.parse(options.body).inputs.cron_slot, String(slot / 1000));
    return Response.json({ workflow_run_id: 456 });
  });
  await worker.scheduled({ scheduledTime: observed }, env);
  await worker.scheduled({ scheduledTime: delayed }, env);
  assert.equal(request.mock.callCount(), 2);
});

test("refusal or unknown response does not leak the token or retry", async (t) => {
  t.mock.method(Date, "now", () => controller.scheduledTime);
  const request = t.mock.method(globalThis, "fetch", async () => new Response("placeholder", {
    status: 403,
  }));
  await assert.rejects(worker.scheduled(controller, env), /^Error: GitHub dispatch returned HTTP 403$/);
  request.mock.mockImplementationOnce(async () => { throw new Error("placeholder"); });
  await assert.rejects(worker.scheduled(controller, env), /^Error: GitHub dispatch response unavailable$/);
  request.mock.mockImplementationOnce(async () => Response.json({}));
  await assert.rejects(worker.scheduled(controller, env), /^Error: GitHub dispatch response missing run ID$/);
  request.mock.mockImplementationOnce(async () => Response.redirect("https://example.org/"));
  await assert.rejects(worker.scheduled(controller, env), /^Error: GitHub dispatch returned HTTP 302$/);
  assert.equal(request.mock.callCount(), 4);
});
