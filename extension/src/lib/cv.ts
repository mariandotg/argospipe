import { labelOf } from "./extract";

const RESUME = /resum|\bcv\b|curr[ií]cul|hoja de vida/i;
const NOT_RESUME = /cover|carta|motivation|motivaci|portfolio|transcript/i;

export type ToFiles = (file: File) => FileList;

function defaultToFiles(file: File): FileList {
  const transfer = new DataTransfer();
  transfer.items.add(file);
  return transfer.files;
}

/** File inputs whose label, name or id says resume or CV. Hidden inputs count: ATS hide them behind a button. */
export function resumeInputs(doc: Document): HTMLInputElement[] {
  return Array.from(doc.querySelectorAll<HTMLInputElement>('input[type="file"]')).filter((input) => {
    if (input.disabled || input.closest("argos-ui")) return false;
    const text = `${labelOf(input)} ${input.name} ${input.id}`;
    return RESUME.test(text) && !NOT_RESUME.test(text);
  });
}

export function dataUrlToFile(dataUrl: string, name: string): File {
  const [header, base64 = ""] = dataUrl.split(",", 2);
  const type = /data:([^;]+)/.exec(header)?.[1] ?? "application/pdf";
  const binary = atob(base64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  return new File([bytes], name, { type });
}

/** Puts the file into each resume input (only empty ones unless force). Returns how many took it. Never submits. */
export function attachCv(doc: Document, file: File, force = false, toFiles: ToFiles = defaultToFiles): number {
  let attached = 0;
  for (const input of resumeInputs(doc)) {
    if (!force && input.files && input.files.length > 0) continue;
    try {
      input.files = toFiles(file);
    } catch {
      continue;
    }
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
    const visible = input.closest("label") ?? input.parentElement;
    if (visible instanceof HTMLElement) visible.style.outline = "2px solid #e0b400";
    attached++;
  }
  return attached;
}
