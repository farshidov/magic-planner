import type { OkrLevel } from "./types";
import type { WorkItem } from "./types";

export const LEVELS: OkrLevel[] = ["objective", "key_result", "initiative", "task"];

const PARENT_OF: Record<OkrLevel, OkrLevel | null> = {
  objective: null,
  key_result: "objective",
  initiative: "key_result",
  task: "initiative",
};

export function canAttach(childLevel: OkrLevel | null | undefined, parentLevel: OkrLevel | null | undefined): boolean {
  const child = childLevel || "task";
  if (!parentLevel) return true;
  if (child === "objective") return false;
  return PARENT_OF[child] === parentLevel;
}

export function gapLevels(childLevel: OkrLevel | null | undefined, parentLevel: OkrLevel | null | undefined): OkrLevel[] {
  const child = childLevel || "task";
  if (canAttach(child, parentLevel)) return [];
  if (!parentLevel) return [];
  const pi = LEVELS.indexOf(parentLevel);
  const ci = LEVELS.indexOf(child);
  if (pi < 0 || ci <= pi) return [];
  return LEVELS.slice(pi + 1, ci);
}

export function wouldCycle(byId: Map<string, WorkItem>, childId: string, parentId: string): boolean {
  if (childId === parentId) return true;
  const seen = new Set<string>();
  let cur: string | null = parentId;
  while (cur) {
    if (cur === childId) return true;
    if (seen.has(cur)) break;
    seen.add(cur);
    cur = byId.get(cur)?.parent_id ?? null;
  }
  return false;
}
