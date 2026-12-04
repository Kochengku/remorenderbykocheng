import fs from "node:fs/promises";
import path from "node:path";
import crypto from "node:crypto";

const root = "/workspace";
const publicDir = path.join(root, "public", "remorender-fonts");

const mode = process.env.FONT_MODE || "download";
const selectedFallback = process.env.FONT_FALLBACK || "Liberation Sans";

const fallbackFonts = new Set([
  "Liberation Sans",
  "Liberation Serif",
  "DejaVu Sans",
  "DejaVu Serif",
  "DejaVu Sans Mono",
]);

if (!["download", "system"].includes(mode)) {
  throw new Error("FONT_MODE tidak valid.");
}

if (!fallbackFonts.has(selectedFallback)) {
  throw new Error("FONT_FALLBACK tidak tersedia.");
}

const extensions = new Set([
  ".html", ".htm", ".css", ".scss", ".sass",
  ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs",
  ".vue", ".svelte",
]);

const ignored = new Set([
  "node_modules", ".git", ".next", "dist",
  "build", ".remotion",
]);

const hash = (value) =>
  crypto.createHash("sha256").update(value).digest("hex").slice(0, 16);

async function walk(dir) {
  const result = [];

  for (const entry of await fs.readdir(dir, { withFileTypes: true })) {
    if (ignored.has(entry.name)) continue;

    const file = path.join(dir, entry.name);

    if (entry.isSymbolicLink()) {
      throw new Error("Symbolic link tidak diizinkan dalam proyek.");
    }

    if (entry.isDirectory()) {
      result.push(...await walk(file));
    } else if (
      entry.isFile() &&
      extensions.has(path.extname(entry.name).toLowerCase())
    ) {
      result.push(file);
    }
  }

  return result;
}

async function download(url) {
  const response = await fetch(url, {
    headers: {
      "User-Agent":
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
    },
    signal: AbortSignal.timeout(30000),
  });

  if (!response.ok) {
    throw new Error(`HTTP ${response.status} saat mengunduh ${url}`);
  }

  return response;
}

function escapeCss(value) {
  return value.replaceAll("\\", "\\\\").replaceAll('"', '\\"');
}

function makeFallbackCss(url) {
  const parsed = new URL(url);
  const families = parsed.searchParams.getAll("family");

  const rules = [];

  for (const item of families) {
    const family = decodeURIComponent(item.split(":")[0])
      .replaceAll("+", " ")
      .trim();

    if (!family) continue;

    rules.push(
      [
        "@font-face {",
        `  font-family: "${escapeCss(family)}";`,
        `  src: local("${escapeCss(selectedFallback)}");`,
        "  font-style: normal;",
        "  font-weight: 100 900;",
        "  font-display: swap;",
        "}",
      ].join("\n"),
    );
  }

  if (!rules.length) {
    rules.push(
      `:root { --remorender-font-fallback: "${escapeCss(selectedFallback)}"; }`,
    );
  }

  return rules.join("\n\n");
}

const files = await walk(root);
const googleCssPattern =
  /https?:\/\/fonts\.googleapis\.com\/css2?\?[^"'`\s)<>]+/g;

const stagedAssets = new Map();
const stagedSources = new Map();

let processed = 0;

for (const file of files) {
  const stat = await fs.stat(file);
  if (stat.size > 4 * 1024 * 1024) continue;

  const originalContent = await fs.readFile(file, "utf8");
  let content = originalContent;

  const urls = [...new Set(content.match(googleCssPattern) || [])];

  for (const originalUrl of urls) {
    const url = originalUrl.replace(/&amp;/g, "&");
    const cssName = `google-${hash(url)}.css`;
    const cssPath = path.join(publicDir, cssName);

    let css;

    try {
      if (mode === "system") {
        css = makeFallbackCss(url);
        console.log(`Font pengganti lokal: ${selectedFallback}`);
      } else {
        const response = await download(url);
        css = await response.text();

        const fontPattern =
          /https?:\/\/fonts\.gstatic\.com\/[^"'`\s)<>]+/g;
        const fontUrls = [...new Set(css.match(fontPattern) || [])];

        for (const fontUrl of fontUrls) {
          const extension =
            path.extname(new URL(fontUrl).pathname) || ".woff2";

          const fontName = `font-${hash(fontUrl)}${extension}`;
          const fontResponse = await download(fontUrl);
          const fontBuffer = Buffer.from(
            await fontResponse.arrayBuffer(),
          );

          if (!fontBuffer.length) {
            throw new Error(`File font kosong: ${fontUrl}`);
          }

          stagedAssets.set(
            path.join(publicDir, fontName),
            fontBuffer,
          );

          css = css.replaceAll(
            fontUrl,
            `/remorender-fonts/${fontName}`,
          );
        }
      }

      stagedAssets.set(cssPath, css);
      content = content.replaceAll(
        originalUrl,
        `/remorender-fonts/${cssName}`,
      );

      processed++;
    } catch (error) {
      throw new Error([
        "FONT_EXTERNAL_DOWNLOAD_FAILED",
        "",
        "Font Google tidak berhasil diproses.",
        `URL: ${url}`,
        `Penyebab: ${error.message}`,
        "",
        "Pilih tindakan font di halaman render untuk melanjutkan.",
      ].join("\n"));
    }
  }

  if (content !== originalContent) {
    stagedSources.set(file, content);
  }
}


// PACKAGE GOOGLE FONT METADATA
// Hanya proses metadata font yang benar-benar diimpor oleh proyek.
const usedFontModules = new Set();
const packageImportPattern =
  /@remotion\/google-fonts\/([A-Za-z0-9_-]+)/g;

for (const file of files) {
  if (!/\.[cm]?[jt]sx?$/i.test(file)) continue;

  const stat = await fs.stat(file);
  if (stat.size > 4 * 1024 * 1024) continue;

  const source = await fs.readFile(file, "utf8");
  for (const match of source.matchAll(packageImportPattern)) {
    usedFontModules.add(match[1]);
  }
}

const packageMetadataFiles = [];

for (const moduleName of usedFontModules) {
  for (const [format, extension] of [
    ["esm", ".mjs"],
    ["cjs", ".js"],
  ]) {
    const file = path.join(
      root,
      "node_modules/@remotion/google-fonts/dist",
      format,
      moduleName + extension,
    );

    try {
      await fs.access(file);
      packageMetadataFiles.push(file);
    } catch {
      // Modul untuk format ini memang tidak tersedia.
    }
  }
}

const packageFontAssetMap = new Map();
let packageMetadataCount = 0;
let packageFontCount = 0;

for (const file of packageMetadataFiles) {
  const originalContent = await fs.readFile(file, "utf8");
  let content = originalContent;

  const fontPattern =
    /https:\/\/fonts\.gstatic\.com\/[^"'`\s]+/g;
  const fontUrls = [...new Set(content.match(fontPattern) || [])];

  for (const fontUrl of fontUrls) {
    let localName = packageFontAssetMap.get(fontUrl);

    if (!localName) {
      const extension =
        path.extname(new URL(fontUrl).pathname) || ".woff2";
      localName = `font-${hash(fontUrl)}${extension}`;

      const fontResponse = await download(fontUrl);
      const fontBuffer = Buffer.from(
        await fontResponse.arrayBuffer(),
      );

      if (!fontBuffer.length) {
        throw new Error(`File font kosong: ${fontUrl}`);
      }

      stagedAssets.set(
        path.join(publicDir, localName),
        fontBuffer,
      );

      packageFontAssetMap.set(fontUrl, localName);
      packageFontCount++;
    }

    content = content.replaceAll(
      fontUrl,
      `./public/remorender-fonts/${localName}`,
    );
  }

  if (content !== originalContent) {
    stagedSources.set(file, content);
    packageMetadataCount++;
  }
}

console.log(
  `METADATA GOOGLE FONTS: ${packageMetadataCount} file, ${packageFontCount} font lokal dari ${usedFontModules.size} modul terpakai.`,
);

await fs.mkdir(publicDir, { recursive: true });

for (const [file, content] of stagedAssets) {
  await fs.writeFile(file, content);
}

for (const [file, content] of stagedSources) {
  await fs.writeFile(file, content);
}

console.log(
  `FONT VENDOR SELESAI: ${processed} stylesheet diproses dengan mode ${mode}.`,
);
