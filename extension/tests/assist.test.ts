import { beforeEach, describe, expect, it, vi } from "vitest";
import { assist } from "../src/lib/assist";
import { mountBox } from "../src/lib/box";
import { extractFields, toWire } from "../src/lib/extract";
import { HIGHLIGHT } from "../src/lib/fill";
import type { Api, FieldResult, Job, WireField } from "../src/lib/types";

const FORM = `
<form id="apply">
  <label for="email">Email *</label><input id="email" type="email" required />
  <input aria-label="Phone" type="tel" />
  <span id="li-label">LinkedIn profile</span><input aria-labelledby="li-label" name="li" />
  <label>Cover letter <textarea name="cover"></textarea></label>
  <div><p>Years of experience</p><div><input name="years" type="number" /></div></div>
  <label for="sen">Seniority</label>
  <select id="sen"><option value="">Choose</option><option value="jr">Junior</option><option value="sr">Senior</option></select>
  <fieldset><legend>¿Sos empleado de Naranja X?</legend>
    <label><input type="radio" name="nx" value="si" />Sí</label>
    <label><input type="radio" name="nx" value="no" />No</label>
  </fieldset>
  <fieldset><legend>Remote?</legend>
    <label><input type="radio" name="remote" value="y" />Yes</label>
    <label><input type="radio" name="remote" value="n" />No</label>
  </fieldset>
  <label><input type="checkbox" name="news" />Send me news</label>
  <div role="combobox" aria-label="Country" tabindex="0"></div>
  <input type="file" name="resume" aria-label="Resume" />
  <input type="hidden" name="csrf" value="x" />
  <input type="password" name="pw" aria-label="Password" />
  <input type="text" name="ghost" aria-label="Ghost" style="display:none" />
  <button type="submit">Submit</button>
</form>`;

function answer(id: string, value: string | null, mode: FieldResult["mode"], source: FieldResult["source"] = "fact"): FieldResult {
  return { id, label: id, value, mode, source };
}

function fakeApi(answers: (fields: WireField[]) => FieldResult[]): Api & { calls: WireField[][] } {
  const calls: WireField[][] = [];
  return {
    calls,
    fill: async (_jobId, fields) => {
      calls.push(fields);
      return answers(fields);
    },
  };
}

const byLabel = (fields: WireField[], label: string): WireField => {
  const found = fields.find((f) => f.label === label);
  if (!found) throw new Error(`no field ${label}: ${fields.map((f) => f.label).join(" | ")}`);
  return found;
};

beforeEach(() => {
  document.body.innerHTML = FORM;
});

describe("extractFields", () => {
  it("finds labels from for, aria, labelledby, wrapping label and nearby text", () => {
    const wire = toWire(extractFields(document));
    const labels = wire.map((f) => f.label);
    expect(labels).toEqual([
      "Email",
      "Phone",
      "LinkedIn profile",
      "Cover letter",
      "Years of experience",
      "Seniority",
      "¿Sos empleado de Naranja X?",
      "Remote?",
      "Send me news",
      "Country",
      "Resume",
    ]);
    expect(byLabel(wire, "Email")).toMatchObject({ type: "email", required: true });
    expect(byLabel(wire, "Seniority").options).toEqual(["Junior", "Senior"]);
    expect(byLabel(wire, "¿Sos empleado de Naranja X?")).toMatchObject({ type: "radio", options: ["Sí", "No"] });
    expect(byLabel(wire, "Country").type).toBe("custom");
    expect(byLabel(wire, "Resume").type).toBe("file");
  });

  it("keeps ids stable between runs", () => {
    const first = toWire(extractFields(document)).map((f) => f.id);
    expect(toWire(extractFields(document)).map((f) => f.id)).toEqual(first);
  });
});

describe("assist", () => {
  it("fills native fields with events, adds copy and human cards, never submits", async () => {
    const submitted = vi.fn((event: Event) => event.preventDefault());
    document.getElementById("apply")!.addEventListener("submit", submitted);
    const inputEvents = vi.fn();
    document.getElementById("email")!.addEventListener("input", inputEvents);
    const api = fakeApi((fields) => [
      answer(byLabel(fields, "Email").id, "me@example.com", "fill"),
      answer(byLabel(fields, "Seniority").id, "Senior", "fill"),
      answer(byLabel(fields, "Remote?").id, "Yes", "fill"),
      answer(byLabel(fields, "Send me news").id, "false", "fill"),
      answer(byLabel(fields, "Country").id, "Argentina", "copy"),
      answer(byLabel(fields, "Cover letter").id, "Long text.", "copy", "llm"),
      answer(byLabel(fields, "¿Sos empleado de Naranja X?").id, null, "human", "guard"),
      answer(byLabel(fields, "Years of experience").id, "lots", "fill"),
    ]);

    const results = await assist(document, api, "job1");

    const email = document.getElementById("email") as HTMLInputElement;
    expect(email.value).toBe("me@example.com");
    expect(email.style.backgroundColor).toBe(HIGHLIGHT);
    expect(inputEvents).toHaveBeenCalled();
    expect((document.getElementById("sen") as HTMLSelectElement).value).toBe("sr");
    expect((document.querySelector('input[name="remote"][value="y"]') as HTMLInputElement).checked).toBe(true);
    expect(document.querySelectorAll('input[name="nx"]:checked')).toHaveLength(0);
    expect(submitted).not.toHaveBeenCalled();

    const cards = Array.from(document.querySelectorAll("[data-argos-card]"));
    const texts = cards.map((card) => card.shadowRoot!.textContent);
    expect(texts.some((t) => t!.includes("Argentina") && t!.includes("Copiar"))).toBe(true);
    const human = cards.find((card) => card.shadowRoot!.querySelector(".human"))!;
    expect(human.previousElementSibling!.querySelector("legend")!.textContent).toContain("Naranja");
    expect(human.shadowRoot!.textContent).toContain("Respondé vos: pregunta de elegibilidad");
    expect(human.shadowRoot!.querySelector("button")).toBeNull();

    expect(api.calls[0].some((f) => f.type === "file")).toBe(false);
    const years = results.find((r) => r.value === "lots")!;
    expect(years.mode).toBe("fill");
  });

  it("turns a fill it cannot apply into a copy card", async () => {
    const api = fakeApi((fields) => [answer(byLabel(fields, "Seniority").id, "Principal", "fill")]);

    const [result] = await assist(document, api, "job1");

    expect(result.mode).toBe("copy");
    expect((document.getElementById("sen") as HTMLSelectElement).value).toBe("");
    expect(document.querySelectorAll("[data-argos-card]")).toHaveLength(1);
  });

  it("writes nothing in cards-only mode", async () => {
    const api = fakeApi((fields) => [answer(byLabel(fields, "Email").id, "me@example.com", "fill")]);

    const [result] = await assist(document, api, "job1", false);

    expect((document.getElementById("email") as HTMLInputElement).value).toBe("");
    expect(result.mode).toBe("copy");
  });

  it("replaces old cards when it runs again", async () => {
    const api = fakeApi((fields) => [answer(byLabel(fields, "Country").id, "AR", "copy")]);

    await assist(document, api, "job1");
    await assist(document, api, "job1");

    expect(document.querySelectorAll("[data-argos-card]")).toHaveLength(1);
    expect(toWire(extractFields(document)).some((f) => f.label === "AR")).toBe(false);
  });
});

describe("mountBox", () => {
  const job: Job = {
    id: "abcd1234",
    company: "Acme",
    title: "Backend",
    url: null,
    score: 85,
    lang: "en",
    kit: { cv_variant: "java", note: "Fits.", recruiter_message: "Hola Acme." },
    cv: "java",
    cv_file: "cv-java-en.pdf",
  };

  function deps(now: { t: number }) {
    return {
      listJobs: vi.fn(async (q: string) => [job].filter((j) => j.company.toLowerCase().includes(q.toLowerCase()))),
      chooseJob: vi.fn(),
      attachCv: vi.fn(),
      revealCv: vi.fn(async () => undefined),
      markApplied: vi.fn(async () => undefined),
      endSession: vi.fn(),
      now: () => now.t,
    };
  }

  it("shows the kit and marks applied with the elapsed minutes", async () => {
    const now = { t: 0 };
    const d = deps(now);
    const box = mountBox(document, job, d);
    const root = box.host.shadowRoot!;

    expect(root.textContent).toContain("Acme — Backend");
    expect(root.textContent).toContain("Hola Acme.");
    expect(root.textContent).toContain("CV: cv-java-en.pdf");
    expect(root.querySelector("a[download]")).toBeNull();
    now.t = 7.5 * 60000;
    box.tick();
    expect(root.querySelector(".timer")!.textContent).toBe("07:30");
    (root.querySelector(".sent") as HTMLButtonElement).click();
    await Promise.resolve();
    expect(d.markApplied).toHaveBeenCalledWith("abcd1234", 7.5);
  });

  it("offers the inbox when the page has no known offer", async () => {
    const d = deps({ t: 0 });
    const box = mountBox(document, null, d);
    await new Promise((resolve) => setTimeout(resolve, 0));
    const pick = box.host.shadowRoot!.querySelector(".pick") as HTMLButtonElement;

    pick.click();

    expect(d.chooseJob).toHaveBeenCalledWith(job);
    expect(box.host.shadowRoot!.textContent).toContain("Hola Acme.");
  });

  it("lists answers with copy buttons and human ones without", () => {
    const box = mountBox(document, job, deps({ t: 0 }));

    box.addAnswers([answer("Phone", "+54 11", "copy"), answer("Visa?", null, "human", "guard")]);

    const rows = box.host.shadowRoot!.querySelectorAll(".answer");
    expect(rows[0].querySelector("button")).not.toBeNull();
    expect(rows[1].textContent).toContain("Respondé vos");
    expect(rows[1].querySelector("button")).toBeNull();
  });

  it("attaches, reveals and reports the attached CV", async () => {
    const d = deps({ t: 0 });
    const box = mountBox(document, job, d);
    const root = box.host.shadowRoot!;

    (root.querySelector(".attach-cv") as HTMLButtonElement).click();
    (root.querySelector(".reveal-cv") as HTMLButtonElement).click();
    box.cvAttached("cv-java-en.pdf");

    expect(d.attachCv).toHaveBeenCalledOnce();
    expect(d.revealCv).toHaveBeenCalledWith(job);
    expect(root.querySelector(".cv-status")!.textContent).toContain("Adjuntado: cv-java-en.pdf");
  });

  it("resumes the timer of a session after a redirect and ends it on close", () => {
    const now = { t: 10 * 60000 };
    const d = deps(now);
    const box = mountBox(document, job, d, 4 * 60000);

    box.tick();
    expect(box.host.shadowRoot!.querySelector(".timer")!.textContent).toBe("06:00");
    expect(box.minutes()).toBe(6);

    (box.host.shadowRoot!.querySelector(".row button") as HTMLButtonElement).click();
    expect(d.endSession).toHaveBeenCalledOnce();
    expect(box.host.isConnected).toBe(false);
  });
});
