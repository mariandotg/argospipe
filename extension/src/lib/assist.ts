import { attachCard } from "./cards";
import { extractFields, toWire } from "./extract";
import { applyValue } from "./fill";
import type { Api, FieldResult } from "./types";

/** Set to false for "cards only": nothing is written into the page. */
export const FILL_ENABLED = true;

/** Extracts this document's fields, asks /fill, fills what it can and adds cards. Never submits. */
export async function assist(
  doc: Document,
  api: Api,
  jobId: string,
  fill: boolean = FILL_ENABLED,
): Promise<FieldResult[]> {
  for (const old of Array.from(doc.querySelectorAll("[data-argos-card]"))) old.remove();
  const fields = extractFields(doc);
  const wire = toWire(fields).filter((field) => field.type !== "file");
  if (wire.length === 0) return [];
  const byId = new Map(fields.map((field) => [field.id, field]));
  const results = await api.fill(jobId, wire);
  return results.map((result) => {
    const field = byId.get(result.id);
    if (!field) return result;
    let shown = result;
    if (result.mode === "fill" && result.value !== null) {
      if (!fill || !applyValue(field, result.value)) shown = { ...result, mode: "copy" };
    }
    attachCard(field, shown);
    return shown;
  });
}
