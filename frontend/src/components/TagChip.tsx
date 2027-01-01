import React, { createContext, useContext } from 'react';
import { Check } from '@phosphor-icons/react';
import { normalizeTag } from '../utils/tags';

export type TagColorPreset = 'violet' | 'teal' | 'magenta' | 'indigo' | 'sky' | 'slate';

export const TAG_COLOR_PRESETS: TagColorPreset[] = [
  'violet',
  'teal',
  'magenta',
  'indigo',
  'sky',
  'slate'
];

/** The dot of a tag, in each theme. The name has the normal text color. */
export const TAG_COLORS: Record<TagColorPreset, { dark: string; light: string }> = {
  violet: { dark: '#cbb8ff', light: '#4b2bb0' },
  teal: { dark: '#7fe0d4', light: '#0b5f58' },
  magenta: { dark: '#ff9fd8', light: '#9c1f6b' },
  indigo: { dark: '#a9bcff', light: '#2a3fb0' },
  sky: { dark: '#86d3ff', light: '#075985' },
  slate: { dark: '#c5ccdb', light: '#3b4558' }
};

export function isCustomHex(val?: string | null): boolean {
  return typeof val === 'string' && /^#[0-9a-fA-F]{6}$/.test(val.trim());
}

/** A custom color, made lighter on a dark page and darker on a light page, so that the dot stays visible. */
export function customDotColor(hex: string, isLightMode: boolean): string {
  const channel = (at: number) => {
    const value = parseInt(hex.trim().slice(at, at + 2), 16);
    const shown = isLightMode ? value * 0.6 : Math.min(255, value * 1.35 + 45);
    return Math.round(shown).toString(16).padStart(2, '0');
  };
  return `#${channel(1)}${channel(3)}${channel(5)}`;
}

// Hashes by char code sum mod 6; 'prod' and 'mis-bpdlh' are pinned.
export function resolveTagColor(
  tagName: string,
  tagColorsMap?: Record<string, TagColorPreset | string>
): TagColorPreset {
  const norm = normalizeTag(tagName);
  if (tagColorsMap && tagColorsMap[norm]) {
    const val = tagColorsMap[norm] as TagColorPreset;
    if (TAG_COLOR_PRESETS.includes(val)) {
      return val;
    }
  }

  if (norm === 'prod') return 'violet';
  if (norm === 'mis-bpdlh') return 'teal';

  let sum = 0;
  for (let i = 0; i < norm.length; i++) {
    sum += norm.charCodeAt(i);
  }
  const idx = Math.abs(sum) % TAG_COLOR_PRESETS.length;
  return TAG_COLOR_PRESETS[idx];
}

/** The colors that an administrator chose, by tag. */
export const TagColors = createContext<Record<string, string> | undefined>(undefined);

interface TagChipProps {
  tag: string;
  /** Another text than the tag, such as DC for the site dc. */
  label?: string;
  /** Instead of the saved colors, for the preview in Preferences. */
  tagColorsMap?: Record<string, string>;
  /** False for a choice that is not a tag, such as "All systems". */
  dot?: boolean;
  onClick?: () => void;
  selected?: boolean;
  /** The tag goes away on save. */
  struck?: boolean;
  id?: string;
  children?: React.ReactNode;
}

/** A neutral chip: the name, and a dot in the color of the tag. A chosen one has a check mark and a thicker outline, so nobody needs color to see it. */
export const TagChip: React.FC<TagChipProps> = ({ tag, label, tagColorsMap, dot = true, onClick, selected = false, struck, id, children }) => {
  const saved = useContext(TagColors);
  const colors = tagColorsMap ?? saved;
  const custom = colors?.[normalizeTag(tag)];
  const color = isCustomHex(custom)
    ? { dark: customDotColor(custom!, false), light: customDotColor(custom!, true) }
    : TAG_COLORS[resolveTagColor(tag, colors)];

  const content = (
    <>
      {selected ? <Check size={12} weight="bold" aria-hidden="true" /> : dot ? <i className="tag-chip-dot" style={{ '--dot-dark': color.dark, '--dot-light': color.light } as React.CSSProperties} aria-hidden="true" /> : null}
      <span>{label ?? tag}</span>
    </>
  );
  return onClick
    ? <button type="button" id={id} className="tag-chip" aria-pressed={selected} onClick={onClick}>{content}</button>
    : <span id={id} className={`tag-chip ${struck ? 'is-struck' : ''}`.trim()}>{content}{children}</span>;
};

export default TagChip;
