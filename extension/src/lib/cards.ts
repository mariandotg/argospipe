import type { Field } from "./extract";
import type { FieldResult } from "./types";

export const UI_TAG = "argos-ui";

const CARD_CSS = `
:host { all: initial; display: block; margin: 4px 0 8px; }
.card { font: 13px/1.4 system-ui, sans-serif; border-radius: 6px; padding: 8px 10px;
  max-width: 520px; color: #1b1b1b; }
.copy { background: #fff8d6; border: 1px solid #e0b400; }
.human { background: #ffe3e0; border: 1px solid #c62828; }
.q { font-weight: 600; margin-bottom: 4px; }
.v { white-space: pre-wrap; margin-bottom: 6px; }
button { font: inherit; cursor: pointer; border: 1px solid #888; border-radius: 4px;
  background: #fff; padding: 2px 8px; }
`;

export function uiHost(doc: Document): { host: HTMLElement; root: ShadowRoot } {
  const host = doc.createElement(UI_TAG);
  const root = host.attachShadow({ mode: "open" });
  const style = doc.createElement("style");
  style.textContent = CARD_CSS;
  root.append(style);
  return { host, root };
}

export function copyButton(doc: Document, text: string, label = "Copiar"): HTMLButtonElement {
  const button = doc.createElement("button");
  button.type = "button";
  button.textContent = label;
  button.addEventListener("click", (event) => {
    event.preventDefault();
    event.stopPropagation();
    void navigator.clipboard?.writeText(text).then(() => {
      button.textContent = "Copiado";
    });
  });
  return button;
}

function anchorOf(field: Field): HTMLElement {
  const last = field.elements[field.elements.length - 1];
  if (field.type === "radio") return (last.closest("fieldset") as HTMLElement | null) ?? last;
  return last;
}

/** Inline card after the field: a copy card, or a red "answer it yourself" card. */
export function attachCard(field: Field, result: FieldResult): HTMLElement | null {
  if (result.mode === "fill") return null;
  const doc = field.elements[0].ownerDocument;
  const { host, root } = uiHost(doc);
  host.setAttribute("data-argos-card", field.id);
  const card = doc.createElement("div");
  card.className = `card ${result.mode}`;
  const question = doc.createElement("div");
  question.className = "q";
  question.textContent = result.label || field.label;
  card.append(question);
  if (result.mode === "copy" && result.value) {
    const value = doc.createElement("div");
    value.className = "v";
    value.textContent = result.value;
    card.append(value, copyButton(doc, result.value));
  } else {
    const note = doc.createElement("div");
    note.textContent =
      result.source === "guard"
        ? "Respondé vos: pregunta de elegibilidad."
        : "Respondé vos: no hay datos para esta pregunta.";
    card.append(note);
  }
  root.append(card);
  anchorOf(field).insertAdjacentElement("afterend", host);
  return host;
}
