import type { WireField } from "./types";

export const ID_ATTR = "data-argos-id";

export interface Field extends WireField {
  elements: HTMLElement[];
}

const SKIP_TYPES = new Set(["hidden", "submit", "button", "reset", "image", "password", "search"]);
const NATIVE_INPUT_TYPES = new Set(["text", "email", "tel", "url", "number", "date", "file"]);
const OWN_UI = "argos-ui";

const clean = (text: string | null | undefined): string =>
  (text ?? "").replace(/\s+/g, " ").replace(/\s*\*\s*$/, "").trim();

function hidden(el: HTMLElement): boolean {
  if (el.closest(`[aria-hidden="true"], [hidden], ${OWN_UI}`)) return true;
  const view = el.ownerDocument.defaultView;
  for (let node: HTMLElement | null = el; node; node = node.parentElement) {
    const style = view?.getComputedStyle(node);
    if (style && (style.display === "none" || style.visibility === "hidden")) return true;
  }
  return false;
}

function textOfIds(doc: Document, ids: string): string {
  return clean(
    ids
      .split(/\s+/)
      .map((id) => doc.getElementById(id)?.textContent ?? "")
      .join(" "),
  );
}

function nearbyText(el: HTMLElement): string {
  let node: HTMLElement | null = el;
  for (let depth = 0; depth < 3 && node; depth++) {
    let sibling = node.previousElementSibling;
    while (sibling) {
      const text = clean(sibling.textContent);
      if (text && text.length <= 300) return text;
      sibling = sibling.previousElementSibling;
    }
    node = node.parentElement;
  }
  return "";
}

export function labelOf(el: HTMLElement): string {
  const doc = el.ownerDocument;
  const labelledBy = el.getAttribute("aria-labelledby");
  if (labelledBy) {
    const text = textOfIds(doc, labelledBy);
    if (text) return text;
  }
  const aria = clean(el.getAttribute("aria-label"));
  if (aria) return aria;
  if (el.id) {
    const label = Array.from(doc.querySelectorAll("label")).find((l) => l.htmlFor === el.id);
    const text = clean(label?.textContent);
    if (text) return text;
  }
  const wrapping = el.closest("label");
  if (wrapping) {
    const text = clean(wrapping.textContent);
    if (text) return text;
  }
  return (
    nearbyText(el) ||
    clean(el.getAttribute("placeholder")) ||
    clean(el.getAttribute("name")) ||
    ""
  );
}

function groupLabel(inputs: HTMLInputElement[]): string {
  const first = inputs[0];
  const legend = first.closest("fieldset")?.querySelector("legend");
  if (legend) return clean(legend.textContent);
  const group = first.closest('[role="radiogroup"], [role="group"]') as HTMLElement | null;
  if (group) {
    const text = group.getAttribute("aria-labelledby")
      ? textOfIds(first.ownerDocument, group.getAttribute("aria-labelledby")!)
      : clean(group.getAttribute("aria-label"));
    if (text) return text;
  }
  const container = first.closest("label")?.parentElement ?? first.parentElement;
  return container ? nearbyText(container) : clean(first.name);
}

function typeOf(el: HTMLElement): string {
  if (el instanceof HTMLTextAreaElement) return "textarea";
  if (el instanceof HTMLSelectElement) return "select";
  if (el instanceof HTMLInputElement) {
    const type = (el.getAttribute("type") ?? "text").toLowerCase();
    return NATIVE_INPUT_TYPES.has(type) || type === "checkbox" ? type : "text";
  }
  return "custom";
}

function stableId(el: HTMLElement, index: number): string {
  const existing = el.getAttribute(ID_ATTR);
  if (existing) return existing;
  const id = `f${index}`;
  el.setAttribute(ID_ATTR, id);
  return id;
}

const CONTROLS =
  'input, textarea, select, [contenteditable="true"], [role="combobox"], [role="textbox"], [role="listbox"]';

export function extractFields(doc: Document): Field[] {
  const fields: Field[] = [];
  const radioGroups = new Map<string, HTMLInputElement[]>();
  let index = 0;
  for (const el of Array.from(doc.querySelectorAll<HTMLElement>(CONTROLS))) {
    index++;
    if (el instanceof HTMLInputElement && SKIP_TYPES.has(el.type)) continue;
    if ((el as HTMLInputElement).disabled || hidden(el)) continue;
    if (!(el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement || el instanceof HTMLSelectElement)) {
      if (el.parentElement?.closest(CONTROLS)) continue;
      if (el.querySelector("input, textarea, select")) continue;
    }
    if (el instanceof HTMLInputElement && el.type === "radio") {
      const key = el.name || `radio-${index}`;
      const group = radioGroups.get(key) ?? [];
      if (group.length === 0) {
        radioGroups.set(key, group);
        fields.push({
          id: stableId(el, index),
          label: "",
          type: "radio",
          options: [],
          required: false,
          elements: group,
        });
      }
      group.push(el);
      continue;
    }
    const options =
      el instanceof HTMLSelectElement
        ? Array.from(el.options)
            .filter((o) => o.value !== "" && clean(o.textContent))
            .map((o) => clean(o.textContent))
        : [];
    fields.push({
      id: stableId(el, index),
      label: labelOf(el),
      type: typeOf(el),
      options,
      required: (el as HTMLInputElement).required || el.getAttribute("aria-required") === "true",
      elements: [el],
    });
  }
  for (const field of fields) {
    if (field.type !== "radio") continue;
    const inputs = field.elements as HTMLInputElement[];
    field.label = groupLabel(inputs);
    field.options = inputs.map((input) => labelOf(input) || input.value);
    field.required = inputs.some((input) => input.required);
  }
  return fields;
}

export function toWire(fields: Field[]): WireField[] {
  return fields.map(({ elements: _elements, ...wire }) => wire);
}
