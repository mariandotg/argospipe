import { labelOf, type Field } from "./extract";

export const HIGHLIGHT = "rgb(255, 243, 163)";

function setNative(el: HTMLElement, prop: "value" | "checked", value: string | boolean): void {
  const proto = Object.getPrototypeOf(el) as object;
  const setter = Object.getOwnPropertyDescriptor(proto, prop)?.set;
  if (setter) setter.call(el, value);
  else (el as unknown as Record<string, unknown>)[prop] = value;
  el.dispatchEvent(new Event("input", { bubbles: true }));
  el.dispatchEvent(new Event("change", { bubbles: true }));
}

function highlight(el: HTMLElement): void {
  el.style.backgroundColor = HIGHLIGHT;
  el.style.outline = "2px solid #e0b400";
}

const same = (a: string, b: string): boolean => a.trim().toLowerCase() === b.trim().toLowerCase();

/** Writes a value into a native control. Never submits. Returns false if it could not. */
export function applyValue(field: Field, value: string): boolean {
  const el = field.elements[0];
  if (field.type === "radio") {
    const target = (field.elements as HTMLInputElement[]).find(
      (input) => same(labelOf(input), value) || same(input.value, value),
    );
    if (!target) return false;
    setNative(target, "checked", true);
    highlight(target.closest("label") ?? target);
    return true;
  }
  if (el instanceof HTMLSelectElement) {
    const option = Array.from(el.options).find(
      (o) => same(o.textContent ?? "", value) || same(o.value, value),
    );
    if (!option) return false;
    setNative(el, "value", option.value);
    highlight(el);
    return true;
  }
  if (el instanceof HTMLInputElement && el.type === "checkbox") {
    if (value !== "true" && value !== "false") return false;
    setNative(el, "checked", value === "true");
    highlight(el.closest("label") ?? el);
    return true;
  }
  if (el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement) {
    if (el.type === "file") return false;
    setNative(el, "value", value);
    highlight(el);
    return true;
  }
  return false;
}
