import { api, boot } from "./session";
import type { Section } from "./types";

export type SectionRoot = { id: string; root_folder_id: string; code: Section };

export const sectionRoots = (): readonly SectionRoot[] => boot?.sections || [];
export const readSections = () => api<{ items: SectionRoot[] }>("/sections");

export function sectionByCode(roots: readonly SectionRoot[], code: string) {
  return roots.find((r) => r.code === code);
}

export function rootFolderId(roots: readonly SectionRoot[], code: Section) {
  return sectionByCode(roots, code)?.root_folder_id;
}
