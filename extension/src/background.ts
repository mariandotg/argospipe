import { isActive, nextSession, type Session } from "./lib/session";
import type { CvFile, FieldResult, Job, WireField } from "./lib/types";

export type Message =
  | { type: "health" }
  | { type: "lookup"; url: string }
  | { type: "jobs"; q: string }
  | { type: "setJob"; job: Job }
  | { type: "currentJob" }
  | { type: "session" }
  | { type: "endSession" }
  | { type: "fill"; jobId: string; fields: WireField[] }
  | { type: "cv"; variant: string; lang: string | null }
  | { type: "reveal"; variant: string; lang: string | null }
  | { type: "attachCv" }
  | { type: "attached"; name: string }
  | { type: "applied"; jobId: string; minutes: number };

const key = (tabId: number): string => `tab:${tabId}`;

async function getSession(tabId: number): Promise<Session | undefined> {
  const stored = (await chrome.storage.session.get(key(tabId)))[key(tabId)] as Session | undefined;
  return isActive(stored, Date.now()) ? stored : undefined;
}

async function endSession(tabId: number): Promise<void> {
  await chrome.storage.session.remove(key(tabId));
}

function inject(tabId: number): void {
  void chrome.scripting
    .executeScript({ target: { tabId, allFrames: true }, files: ["content.js"] })
    .catch(() => undefined);
}

async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  const { port = 8765, token = "" } = await chrome.storage.local.get(["port", "token"]);
  const response = await fetch(`http://127.0.0.1:${port}${path}`, {
    ...init,
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
      ...(init.headers ?? {}),
    },
  });
  if (!response.ok) {
    const body = (await response.json().catch(() => ({}))) as { error?: string };
    throw new Error(body.error ?? `HTTP ${response.status}`);
  }
  if (response.headers.get("Content-Type") === "application/pdf") {
    const bytes = new Uint8Array(await response.arrayBuffer());
    let binary = "";
    for (const byte of bytes) binary += String.fromCharCode(byte);
    const name = decodeURIComponent(response.headers.get("X-Filename") ?? "cv.pdf");
    return { dataUrl: `data:application/pdf;base64,${btoa(binary)}`, name } as T;
  }
  return (await response.json()) as T;
}

async function handle(message: Message, sender: chrome.runtime.MessageSender): Promise<unknown> {
  const tabId = sender.tab?.id;
  switch (message.type) {
    case "health":
      return call("/health");
    case "lookup":
      return call<Job>(`/job?url=${encodeURIComponent(message.url)}`).catch(() => null);
    case "jobs":
      return (await call<{ jobs: Job[] }>(`/jobs?q=${encodeURIComponent(message.q)}`)).jobs;
    case "setJob":
      if (tabId === undefined) return null;
      await chrome.storage.session.set({
        [key(tabId)]: nextSession(await getSession(tabId), message.job, Date.now()),
      });
      await chrome.tabs.sendMessage(tabId, { type: "job", job: message.job });
      return null;
    case "currentJob":
      return tabId === undefined ? null : ((await getSession(tabId))?.job ?? null);
    case "session":
      return tabId === undefined ? null : ((await getSession(tabId)) ?? null);
    case "endSession":
      if (tabId !== undefined) await endSession(tabId);
      return null;
    case "fill": {
      const { fields } = await call<{ fields: FieldResult[] }>("/fill", {
        method: "POST",
        body: JSON.stringify({ job_id: message.jobId, fields: message.fields }),
      });
      if (tabId !== undefined) {
        await chrome.tabs
          .sendMessage(tabId, { type: "answers", results: fields }, { frameId: 0 })
          .catch(() => undefined);
      }
      return fields;
    }
    case "cv": {
      const lang = message.lang ? `?lang=${encodeURIComponent(message.lang)}` : "";
      return call<CvFile>(`/cv/${encodeURIComponent(message.variant)}${lang}`).catch(() => null);
    }
    case "reveal":
      return call("/reveal", {
        method: "POST",
        body: JSON.stringify({ variant: message.variant, lang: message.lang }),
      });
    case "attachCv":
      if (tabId !== undefined) await chrome.tabs.sendMessage(tabId, { type: "attachCv" });
      return null;
    case "attached":
      if (tabId !== undefined) {
        await chrome.tabs
          .sendMessage(tabId, { type: "attached", name: message.name }, { frameId: 0 })
          .catch(() => undefined);
      }
      return null;
    case "applied": {
      const result = await call("/applied", {
        method: "POST",
        body: JSON.stringify({ job_id: message.jobId, minutes: message.minutes }),
      });
      if (tabId !== undefined) await endSession(tabId);
      return result;
    }
  }
}

chrome.runtime.onMessage.addListener((message: Message, sender, sendResponse) => {
  handle(message, sender).then(
    (result) => sendResponse({ ok: true, result }),
    (error: Error) => sendResponse({ ok: false, error: error.message }),
  );
  return true;
});

chrome.action.onClicked.addListener((tab) => {
  if (tab.id !== undefined) inject(tab.id);
});

chrome.tabs.onUpdated.addListener((tabId, info) => {
  if (info.status !== "complete") return;
  void getSession(tabId).then((session) => session && inject(tabId));
});

chrome.tabs.onRemoved.addListener((tabId) => void endSession(tabId));
