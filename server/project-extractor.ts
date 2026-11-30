
import fs from "node:fs/promises";
import path from "node:path";
import { createWriteStream } from "node:fs";
import { pipeline } from "node:stream/promises";
import unzipper from "unzipper";

const MAX_FILES = 3000;
const MAX_FILE_SIZE = 100 * 1024 * 1024;
const MAX_TOTAL_SIZE = 500 * 1024 * 1024;

export async function extractProject(
  zipPath: string,
  destination: string,
) {
  await fs.mkdir(destination, { recursive: true });

  const root = path.resolve(destination);
  const archive = await unzipper.Open.file(zipPath);

  if (archive.files.length > MAX_FILES) {
    throw new Error("ZIP berisi terlalu banyak file.");
  }

  let totalSize = 0;

  for (const entry of archive.files) {
    const relativePath = entry.path;

    if (
      !relativePath ||
      path.posix.isAbsolute(relativePath) ||
      relativePath.includes("\\") ||
      /^[a-zA-Z]:/.test(relativePath)
    ) {
      throw new Error("ZIP memiliki path file yang tidak valid.");
    }

    const parts = relativePath.split("/").filter(Boolean);

    if (
      parts.length === 0 ||
      parts.some((part) => part === "." || part === "..")
    ) {
      throw new Error("ZIP mencoba mengakses folder di luar proyek.");
    }

    if (entry.type !== "File" && entry.type !== "Directory") {
      throw new Error("ZIP mengandung tipe file yang tidak diizinkan.");
    }

    const target = path.resolve(root, ...parts);

    if (!target.startsWith(root + path.sep)) {
      throw new Error("Lokasi ekstraksi tidak diizinkan.");
    }

    if (entry.type === "Directory") {
      await fs.mkdir(target, { recursive: true });
      continue;
    }

    const size = entry.uncompressedSize;

    if (size > MAX_FILE_SIZE) {
      throw new Error(`File terlalu besar: ${relativePath}`);
    }

    totalSize += size;

    if (totalSize > MAX_TOTAL_SIZE) {
      throw new Error("Ukuran total ZIP terlalu besar.");
    }

    await fs.mkdir(path.dirname(target), { recursive: true });

    await pipeline(
      entry.stream(),
      createWriteStream(target, { flags: "wx" }),
    );
  }

  const packageJson = path.join(root, "package.json");

  await fs.access(packageJson);

  const packageData = JSON.parse(
    await fs.readFile(packageJson, "utf8"),
  );

  if (
    !packageData ||
    typeof packageData !== "object" ||
    !packageData.dependencies?.remotion
  ) {
    throw new Error(
      "package.json harus memiliki dependency remotion.",
    );
  }

  return {
    projectDir: root,
    packageName: packageData.name ?? "remotion-project",
  };
}
