import { describe, expect, it } from "vitest";
import { SESSION_TTL_MS, isActive, nextSession } from "../src/lib/session";
import type { Job } from "../src/lib/types";

const job = (id: string): Job => ({
  id,
  company: "Acme",
  title: "Backend",
  url: null,
  score: null,
  lang: "en",
  kit: null,
  cv: null,
  cv_file: null,
});

describe("session", () => {
  it("keeps the start time when the same offer comes back after a redirect", () => {
    const first = nextSession(undefined, job("a"), 1000);

    expect(nextSession(first, job("a"), 9000).startedAt).toBe(1000);
    expect(nextSession(first, job("b"), 9000).startedAt).toBe(9000);
  });

  it("expires after the TTL so old tabs do not get the box again", () => {
    const session = nextSession(undefined, job("a"), 0);

    expect(isActive(session, SESSION_TTL_MS - 1)).toBe(true);
    expect(isActive(session, SESSION_TTL_MS)).toBe(false);
    expect(isActive(undefined, 0)).toBe(false);
    expect(nextSession(session, job("a"), SESSION_TTL_MS).startedAt).toBe(SESSION_TTL_MS);
  });
});
