import { copyButton, uiHost } from "./cards";
import type { FieldResult, Job } from "./types";

export interface BoxDeps {
  listJobs(query: string): Promise<Job[]>;
  chooseJob(job: Job): void;
  attachCv(): void;
  revealCv(job: Job): Promise<unknown>;
  markApplied(jobId: string, minutes: number): Promise<void>;
  endSession(): void;
  now(): number;
}

export interface Box {
  host: HTMLElement;
  setJob(job: Job): void;
  addAnswers(results: FieldResult[]): void;
  cvAttached(name: string): void;
  minutes(): number;
  tick(): void;
}

const BOX_CSS = `
.box { position: fixed; right: 16px; bottom: 16px; z-index: 2147483647; width: 340px;
  max-height: 70vh; overflow: auto; background: #fff; border: 1px solid #999; border-radius: 8px;
  box-shadow: 0 4px 16px rgba(0,0,0,.2); padding: 10px 12px; font: 13px/1.4 system-ui, sans-serif;
  color: #1b1b1b; }
.row { display: flex; gap: 6px; align-items: center; justify-content: space-between; }
h2 { font-size: 14px; margin: 0 0 6px; }
.section { border-top: 1px solid #eee; margin-top: 8px; padding-top: 6px; }
.muted { color: #666; }
.answer { margin: 4px 0; }
.human { color: #c62828; }
input { font: inherit; width: 100%; box-sizing: border-box; margin: 4px 0; }
.pick { display: block; width: 100%; text-align: left; margin: 2px 0; }
`;

function el<K extends keyof HTMLElementTagNameMap>(
  doc: Document,
  tag: K,
  text?: string,
  className?: string,
): HTMLElementTagNameMap[K] {
  const node = doc.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

export function mountBox(doc: Document, job: Job | null, deps: BoxDeps, startedAt?: number): Box {
  const { host, root } = uiHost(doc);
  const style = doc.createElement("style");
  style.textContent = BOX_CSS;
  const box = el(doc, "div", undefined, "box");
  root.append(style, box);
  doc.body.append(host);

  const started = startedAt ?? deps.now();
  let current: Job | null = null;
  const timer = el(doc, "span", "00:00", "timer");
  const answers = el(doc, "div", undefined, "section answers");
  const body = el(doc, "div");
  const cvStatus = el(doc, "div", "", "muted cv-status");

  const header = el(doc, "div", undefined, "row");
  const close = el(doc, "button", "×");
  close.type = "button";
  close.title = "Cerrar y olvidar esta postulación";
  close.addEventListener("click", () => {
    deps.endSession();
    host.remove();
  });
  header.append(el(doc, "strong", "argospipe"), timer, close);
  box.append(header, body, answers);

  const minutes = (): number => Math.round(((deps.now() - started) / 60000) * 10) / 10;

  function tick(): void {
    const seconds = Math.floor((deps.now() - started) / 1000);
    const mm = String(Math.floor(seconds / 60)).padStart(2, "0");
    const ss = String(seconds % 60).padStart(2, "0");
    timer.textContent = `${mm}:${ss}`;
  }

  function renderPicker(): void {
    body.replaceChildren(el(doc, "div", "No encontré esta oferta. Elegila del inbox:", "muted"));
    const search = el(doc, "input");
    search.placeholder = "Empresa o título";
    const list = el(doc, "div", undefined, "picker");
    const load = async (): Promise<void> => {
      const jobs = await deps.listJobs(search.value);
      list.replaceChildren(
        ...jobs.map((option) => {
          const button = el(doc, "button", `${option.company} — ${option.title}`, "pick");
          button.type = "button";
          button.addEventListener("click", () => {
            setJob(option);
            deps.chooseJob(option);
          });
          return button;
        }),
      );
    };
    search.addEventListener("input", () => void load());
    body.append(search, list);
    void load();
  }

  function setJob(next: Job): void {
    current = next;
    const title = el(doc, "h2", `${next.company} — ${next.title}`);
    const score = el(doc, "div", next.score !== null ? `Score ${next.score}` : "", "muted");
    body.replaceChildren(title, score);
    if (next.kit) {
      const kit = el(doc, "div", undefined, "section kit");
      kit.append(
        el(doc, "div", `CV: ${next.kit.cv_variant}`),
        el(doc, "div", next.kit.note),
        el(doc, "div", "Mensaje al recruiter:", "muted"),
        el(doc, "div", next.kit.recruiter_message),
        copyButton(doc, next.kit.recruiter_message, "Copiar mensaje"),
      );
      body.append(kit);
    }
    if (next.cv) {
      const chosen = next;
      const attach = el(doc, "button", "Adjuntar CV", "attach-cv");
      attach.type = "button";
      attach.addEventListener("click", () => deps.attachCv());
      const reveal = el(doc, "button", "Mostrar en Finder", "reveal-cv");
      reveal.type = "button";
      reveal.addEventListener("click", () => {
        deps.revealCv(chosen).catch((error: Error) => {
          cvStatus.textContent = `No pude abrir el CV: ${error.message}`;
        });
      });
      cvStatus.textContent = "Si no se adjunta solo, usá Mostrar en Finder y arrastralo.";
      const section = el(doc, "div", undefined, "section cv");
      section.append(el(doc, "div", `CV: ${next.cv_file ?? next.cv}`), attach, reveal, cvStatus);
      body.append(section);
    }
    const sent = el(doc, "button", "Lo envié", "sent");
    sent.type = "button";
    sent.addEventListener("click", () => {
      if (!current) return;
      sent.disabled = true;
      const spent = minutes();
      deps.markApplied(current.id, spent).then(
        () => {
          sent.textContent = `Marcada como aplicada (${spent} min)`;
        },
        () => {
          sent.disabled = false;
          sent.textContent = "Error. Reintentar";
        },
      );
    });
    const actions = el(doc, "div", undefined, "section");
    actions.append(sent);
    body.append(actions);
  }

  function addAnswers(results: FieldResult[]): void {
    for (const result of results) {
      const row = el(doc, "div", undefined, `answer ${result.mode}`);
      row.append(el(doc, "div", result.label, "muted"));
      if (result.value && result.mode !== "human") {
        row.append(el(doc, "div", result.value), copyButton(doc, result.value));
      } else {
        row.append(el(doc, "div", "Respondé vos", "human"));
      }
      answers.append(row);
    }
  }

  function cvAttached(name: string): void {
    cvStatus.textContent = `Adjuntado: ${name}. Revisá que el formulario lo muestre.`;
  }

  if (job) setJob(job);
  else renderPicker();
  return { host, setJob, addAnswers, cvAttached, minutes, tick };
}
