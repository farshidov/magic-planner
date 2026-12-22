/** Client release. Bump APP_VERSION + NOTES + public/version.json together, and CACHE in public/sw.js. */

export const APP_VERSION = "0.12.12";

/** Keep equal to `CACHE` in `frontend/public/sw.js`. */
export const SW_CACHE = "workgraph-v74";

export const RELEASE_NOTES: string[] = [
  "اگر بخشی از برنامه نیمه‌کاره دانلود شده باشد، برنامه آن را تشخیص می‌دهد و دوباره دریافتش می‌کند؛ حالا در کروم و فایرفاکسِ آیفون هم.",
]

export const SEEN_VERSION_KEY = "wg_seen_version";
