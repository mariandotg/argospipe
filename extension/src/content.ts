import type { Message } from "./background";
import { assist } from "./lib/assist";
import { type Box, mountBox } from "./lib/box";
import type { Api, FieldResult, Job } from "./lib/types";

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
    __argospipe?: { run(jobId: string): void };
  }
}

function start(): void {
  let box: Box | null = null;
  let running = false;
  const run = (jobId: string): void => {
    if (running) return;
    running = true;
    assist(document, api, jobId)
      .catch((error: Error) => box?.addAnswers([errorResult(error)]))
      .finally(() => {
        running = false;
      });
  };
  window.__argospipe = { run };

  chrome.runtime.onMessage.addListener((message: { type: string; jobId?: string; results?: FieldResult[] }) => {
    if (message.type === "job" && message.jobId) run(message.jobId);
    if (message.type === "answers" && message.results) box?.addAnswers(message.results);
  });

  if (window === window.top) {
    void send<Job | null>({ type: "lookup", url: location.href }).then((job) => {
      box = mountBox(document, job, {
        listJobs: (q) => send<Job[]>({ type: "jobs", q }),
        chooseJob: (chosen) => void send({ type: "setJob", job: chosen }),
        cvUrl: (variant) => send<string | null>({ type: "cv", variant }),
        markApplied: (jobId, minutes) => send({ type: "applied", jobId, minutes }),
        now: () => Date.now(),
      });
      const active = box;
      const timer = setInterval(() => (active.host.isConnected ? active.tick() : clearInterval(timer)), 1000);
      if (job) void send({ type: "setJob", job });
    });
  } else {
    void send<string | null>({ type: "currentJob" }).then((jobId) => jobId && run(jobId));
  }
}

function errorResult(error: Error): FieldResult {
  return { id: "error", label: `Error: ${error.message}`, value: null, mode: "human", source: "guard" };
}

if (window.__argospipe) {
  void send<string | null>({ type: "currentJob" }).then((jobId) => jobId && window.__argospipe?.run(jobId));
} else {
  start();
}
