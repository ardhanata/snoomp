// Case-insensitive tag helpers.

// Site location is a reserved tag; a monitor carries at most one.
export const SITE_TAGS = ['dc', 'drc'] as const;

export const isSiteTag = (tag: string): boolean =>
  (SITE_TAGS as readonly string[]).includes((tag || '').trim().toLowerCase());

export const normalizeTag = (tag: string): string => {
  return (tag || '').trim().toLowerCase();
};

// Splits comma-separated items and deduplicates case-insensitively, keeping first-seen order.
export const normalizeTags = (tags: any): string[] => {
  if (!tags) return [];
  const list = Array.isArray(tags) ? tags : [tags];
  const seen = new Set<string>();
  const out: string[] = [];
  for (const item of list) {
    if (typeof item === 'string') {
      for (const part of item.split(',')) {
        const trimmed = part.trim().toLowerCase();
        if (trimmed && !seen.has(trimmed)) {
          seen.add(trimmed);
          out.push(trimmed);
        }
      }
    }
  }
  return out;
};

export const tagEquals = (a: string | null | undefined, b: string | null | undefined): boolean => {
  if (!a && !b) return true;
  if (!a || !b) return false;
  return a.trim().toLowerCase() === b.trim().toLowerCase();
};

export const tagIncludes = (tags: (string | any)[] | undefined | null, targetTag: string): boolean => {
  if (!tags || !Array.isArray(tags)) return false;
  const target = (targetTag || '').trim().toLowerCase();
  if (!target) return false;
  return tags.some(t => typeof t === 'string' && t.trim().toLowerCase() === target);
};

export const mergeTags = (
  existingTags: (string | any)[] | undefined | null,
  newTags: (string | any)[] | undefined | null
): string[] => {
  return normalizeTags([...(existingTags || []), ...(newTags || [])]);
};

export const removeTags = (
  tags: (string | any)[] | undefined | null,
  tagsToRemove: (string | any)[] | undefined | null
): string[] => {
  const toRemove = new Set(normalizeTags(tagsToRemove));
  return normalizeTags(tags).filter(t => !toRemove.has(t));
};

const ENV_TAGS = ['prod', 'production', 'staging', 'stag', 'dev', 'development', 'test', 'uat'];

/** The system or application a monitor belongs to: its first tag that is not a site or an environment. */
export const systemOf = (tags: any): string | null =>
  normalizeTags(tags).find(t => !isSiteTag(t) && !ENV_TAGS.includes(t)) ?? null;
