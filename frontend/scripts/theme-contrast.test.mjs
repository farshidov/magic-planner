import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const css = readFileSync(join(dirname(fileURLToPath(import.meta.url)), "../src/index.css"), "utf8");

function palette(theme) {
  const block = theme === "light" ? css.match(/@theme\s*\{([^}]+)\}/)?.[1] : css.match(/:root\[data-theme="dark"\]\s*\{([^}]+)\}/)?.[1];
  assert.ok(block, `${theme} palette is defined`);
  return Object.fromEntries(Array.from((block || "").matchAll(/--color-([\w-]+):\s*(#[\da-fA-F]{6})/g), ([, name, color]) => [name, color]));
}

function luminance(hex) {
  const rgb = [1, 3, 5].map((offset) => parseInt(hex.slice(offset, offset + 2), 16) / 255)
    .map((value) => value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4);
  return rgb[0] * 0.2126 + rgb[1] * 0.7152 + rgb[2] * 0.0722;
}

function contrast(a, b) {
  const [low, high] = [luminance(a), luminance(b)].sort((x, y) => x - y);
  return (high + 0.05) / (low + 0.05);
}

for (const theme of ["light", "dark"]) describe(`${theme} theme readability`, () => {
  it("keeps body, metadata and status text readable on every ordinary surface", () => {
    const colors = palette(theme);
    for (const foreground of ["ink", "ink-secondary", "ink-muted", "accent", "success", "warning", "danger", "info", "objective", "key-result", "initiative", "task"]) {
      for (const background of ["canvas", "surface", "surface-subtle", "surface-hover"]) {
        assert.ok(contrast(colors[foreground], colors[background]) >= 4.5, `${theme}: ${foreground} on ${background}`);
      }
    }
  });

  it("keeps colored cards, primary buttons and keyboard focus readable", () => {
    const colors = palette(theme);
    for (const role of ["accent", "success", "warning", "danger", "info", "objective", "key-result", "initiative", "task", "late"]) {
      assert.ok(contrast(colors[role], colors[`${role}-soft`]) >= 4.5, `${theme}: ${role} on soft surface`);
    }
    for (const background of ["canvas", "surface", "surface-subtle", "surface-hover"]) {
      assert.ok(contrast(colors.late, colors[background]) >= 4.5, `${theme}: late on ${background}`);
    }
    assert.ok(contrast(colors["hero-ink"], colors.hero) >= 4.5, `${theme}: Today summary text`);
    for (const background of ["accent", "accent-hover"]) {
      assert.ok(contrast(colors["accent-ink"], colors[background]) >= 4.5, `${theme}: button on ${background}`);
    }
    for (const background of ["canvas", "surface", "surface-subtle", "surface-hover"]) {
      assert.ok(contrast(colors.focus, colors[background]) >= 3, `${theme}: focus on ${background}`);
    }
  });
});
