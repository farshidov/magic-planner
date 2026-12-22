import { createElement } from "react";
import symbolUrl from "./assets/brand/magic-planner-symbol.svg";
import wordmarkUrl from "./assets/brand/magic-planner-wordmark.svg";

/** The product name people read and assistive tech announces. */
export const APP_NAME = "Magic Planner";

/** Approved artwork, used as files, never redrawn. */
export const BRAND_ASSETS = { symbol: symbolUrl, wordmark: wordmarkUrl } as const;

const WORDMARK_RATIO = 1060 / 200;

type LogoProps = {
  /** Rendered height in CSS pixels; width follows the artwork's own proportions. */
  height?: number;
  className?: string;
  /** Pass "" when a parent control already carries the accessible name. */
  alt?: string;
};

/**
 * Full wordmark. The artwork is drawn for light surfaces: in the dark theme it sits on
 * the cream `.wg-brand-plate` (see index.css) instead of being inverted or recoloured.
 */
export function Logo({ height = 24, className, alt = APP_NAME }: LogoProps) {
  return createElement("img", {
    src: wordmarkUrl,
    alt,
    width: Math.round(height * WORDMARK_RATIO),
    height,
    draggable: false,
    decoding: "async",
    className: ["block select-none", className].filter(Boolean).join(" "),
  });
}

/** Standalone M with the tick, for compact headers, avatars and icons. */
export function LogoMark({ height = 28, className, alt = APP_NAME }: LogoProps) {
  return createElement("img", {
    src: symbolUrl,
    alt,
    width: height,
    height,
    draggable: false,
    decoding: "async",
    className: ["block select-none", className].filter(Boolean).join(" "),
  });
}
