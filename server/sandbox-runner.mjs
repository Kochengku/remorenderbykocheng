
import path from "node:path";
import fs from "node:fs";

import { bundle } from "@remotion/bundler";
import {
  getCompositions,
  renderMedia,
} from "@remotion/renderer";

const projectDir = "/workspace";
const outputFile = "/workspace/output.mp4";

const candidates = [
  "src/index.tsx",
  "src/index.ts",
  "src/index.jsx",
  "src/index.js",
  "remotion/index.tsx",
  "remotion/index.ts",
  "remotion/index.jsx",
  "remotion/index.js",
  "index.tsx",
  "index.ts",
  "index.jsx",
  "index.js",
];

const entryPoint = candidates
  .map((file) => path.join(projectDir, file))
  .find((file) => fs.existsSync(file));

if (!entryPoint) {
  throw new Error(
    "Entry point Remotion tidak ditemukan. Gunakan src/index.tsx atau index.tsx."
  );
}

console.log("Entry point:", entryPoint);

const serveUrl = await bundle({
  entryPoint,
  onProgress: (progress) => {
    console.log(`Bundling: ${progress}%`);
  },
});

const compositions = await getCompositions(serveUrl);

if (compositions.length === 0) {
  throw new Error("Tidak ditemukan composition Remotion.");
}

console.log(
  "Compositions:",
  compositions.map((composition) => composition.id)
);

const requestedId = process.env.COMPOSITION_ID;

const composition = requestedId
  ? (compositions.find((item) => item.id === requestedId) || compositions[0])
  : compositions[0];

if (!composition) {
  throw new Error("Tidak ditemukan composition Remotion.");
}

if (requestedId && composition.id !== requestedId) {
  console.warn(
    `Composition "${requestedId}" tidak ditemukan. Otomatis memakai "${composition.id}".`
  );
}

console.log("Rendering:", composition.id);

await renderMedia({
  composition,
  serveUrl,
  codec: "h264",
  outputLocation: outputFile,
  onProgress: ({ progress }) => {
    console.log(`Render: ${Math.round(progress * 100)}%`);
  },
});

console.log("RENDER_COMPLETE");
console.log("OUTPUT:", outputFile);
