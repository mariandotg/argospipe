import type { Job } from "./types";

/** One application in progress in one tab. It survives navigation, so the box can come back after a redirect. */
export interface Session {
  job: Job;
  startedAt: number;
}

export const SESSION_TTL_MS = 2 * 60 * 60 * 1000;

/** Keeps the start time when the same offer is set again (re-injection after a redirect). */
export function nextSession(existing: Session | undefined, job: Job, now: number): Session {
  if (existing && existing.job.id === job.id && isActive(existing, now)) return { job, startedAt: existing.startedAt };
  return { job, startedAt: now };
}

export function isActive(session: Session | undefined, now: number): session is Session {
  return session !== undefined && now - session.startedAt < SESSION_TTL_MS;
}
