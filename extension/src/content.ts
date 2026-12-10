import type { Message } from "./background";
import { assist } from "./lib/assist";
import { type Box, mountBox } from "./lib/box";
import { attachCv, dataUrlToFile, resumeInputs } from "./lib/cv";
import type { Session } from "./lib/session";
import type { Api, CvFile, FieldResult, Job } from "./lib/types";

async function send<T>(message: Message): Promise<T> {
  const reply = (await chrome.runtime.sendMessage(message)) as {
    ok: boolean;
    result?: T;
    error?: string;
  };
  if (!reply.ok) throw new Error(reply.error);
  return reply.result as T;
}

const api: Api = {
  fill: (jobId, fields) => send<FieldResult[]>({ type: "fill", jobId, fields }),
};

declare global {
  interface Window {
    __argospipe?: { run(job: Job): void };
  }
}

async function attachResume(job: Job, force: boolean): Promise<void> {
  if (!job.cv || resumeInputs(document).length === 0) return;
  const cv = await send<CvFile | null>({ type: "cv", variant: job.cv, lang: job.lang });
  if (!cv) return;
  if (attachCv(document, dataUrlToFile(cv.dataUrl, cv.name), force) > 0) {
    await send({ type: "attached", name: cv.name });
  }
}

function start(): void {
  let box: Box | null = null;
  let current: Job | null = null;
  let running = false;
  const run = (job: Job): void => {
    current = job;
    void attachResume(job, false).catch(() => undefined);
    if (running) return;
    running = true;
    assist(document, api, job.id)
      .catch((error: Error) => box?.addAnswers([errorResult(error)]))
      .finally(() => {
        running = false;
      });
  };
  window.__argospipe = { run };

  chrome.runtime.onMessage.addListener(
    (message: { type: string; job?: Job; results?: FieldResult[]; name?: string }) => {
      if (message.type === "job" && message.job) run(message.job);
      if (message.type === "answers" && message.results) box?.addAnswers(message.results);
      if (message.type === "attachCv" && current) void attachResume(current, true).catch(() => undefined);
      if (message.type === "attached" && message.name) box?.cvAttached(message.name);
    },
  );

  if (window === window.top) {
    void (async () => {
      const session = await send<Session | null>({ type: "session" });
      const job = session?.job ?? (await send<Job | null>({ type: "lookup", url: location.href }));
      box = mountBox(document, job, {
        listJobs: (q) => send<Job[]>({ type: "jobs", q }),
        chooseJob: (chosen) => void send({ type: "setJob", job: chosen }),
        attachCv: () => void send({ type: "attachCv" }),
        revealCv: (chosen) => send({ type: "reveal", variant: chosen.cv ?? "", lang: chosen.lang }),
        markApplied: (jobId, minutes) => send({ type: "applied", jobId, minutes }),
        endSession: () => void send({ type: "endSession" }),
        now: () => Date.now(),
      }, session?.startedAt);
      const active = box;
      const timer = setInterval(() => (active.host.isConnected ? active.tick() : clearInterval(timer)), 1000);
      if (job) void send({ type: "setJob", job });
    })();
  } else {
    void send<Job | null>({ type: "currentJob" }).then((job) => job && run(job));
  }
}

function errorResult(error: Error): FieldResult {
  return { id: "error", label: `Error: ${error.message}`, value: null, mode: "human", source: "guard" };
}

if (window.__argospipe) {
  void send<Job | null>({ type: "currentJob" }).then((job) => job && window.__argospipe?.run(job));
} else {
  start();
}
