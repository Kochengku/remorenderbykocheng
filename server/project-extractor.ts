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

  if (!archive.files.length || archive.files.length > MAX_FILES) {
    throw new Error("Jumlah file ZIP tidak valid.");
  }

  let totalSize = 0;
  const packageEntries: string[] = [];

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

    const cleanPath =
      entry.type === "Directory" && relativePath.endsWith("/")
        ? relativePath.slice(0, -1)
        : relativePath;

    const parts = cleanPath.split("/");

    if (
      parts.length === 0 ||
      parts.some(
        (part) => !part || part === "." || part === ".."
      )
    ) {
      throw new Error("ZIP mencoba mengakses folder di luar proyek.");
    }

    if (entry.type !== "File" && entry.type !== "Directory") {
      throw new Error("ZIP mengandung tipe file yang tidak diizinkan.");
    }

    if (
      entry.type === "File" &&
      parts.length <= 2 &&
      parts[parts.length - 1] === "package.json"
    ) {
      packageEntries.push(parts.join("/"));
    }

    if (entry.type === "File") {
      const size = entry.uncompressedSize;

      if (size > MAX_FILE_SIZE) {
        throw new Error(`File terlalu besar: ${relativePath}`);
      }

      totalSize += size;

      if (totalSize > MAX_TOTAL_SIZE) {
        throw new Error("Ukuran total ZIP terlalu besar.");
      }
    }
  }

  if (packageEntries.length !== 1) {
    throw new Error(
      "ZIP harus memiliki tepat satu package.json di root proyek atau satu folder pembungkus.",
    );
  }

  const packagePath = packageEntries[0];
  const packageParts = packagePath.split("/");

  if (packageParts.length > 2) {
    throw new Error(
      "package.json harus berada di root ZIP atau langsung di dalam satu folder pembungkus.",
    );
  }

  const prefix = packageParts.length === 2
    ? packageParts[0] + "/"
    : "";

  for (const entry of archive.files) {
    const relativePath = entry.path;
    const parts = relativePath.split("/").filter(Boolean);

    if (prefix) {
      const isWrapperDirectory =
        entry.type === "Directory" &&
        parts.length === 1 &&
        parts[0] === prefix.slice(0, -1);

      if (!relativePath.startsWith(prefix) && !isWrapperDirectory) {
        throw new Error(
          "ZIP memiliki file di luar folder proyek.",
        );
      }
    }

    const selectedPath = prefix
      ? relativePath.startsWith(prefix)
        ? relativePath.slice(prefix.length)
        : ""
      : relativePath;

    if (!selectedPath) continue;

    const selectedParts = selectedPath.split("/").filter(Boolean);

    if (
      selectedParts.length === 0 ||
      selectedParts.some((part) => part === "." || part === "..")
    ) {
      throw new Error("ZIP memiliki path file yang tidak aman.");
    }

    const target = path.resolve(root, ...selectedParts);

    if (!target.startsWith(root + path.sep)) {
      throw new Error("Lokasi ekstraksi tidak diizinkan.");
    }

    if (entry.type === "Directory") {
      await fs.mkdir(target, { recursive: true });
      continue;
    }

    await fs.mkdir(path.dirname(target), { recursive: true });

    await pipeline(
      entry.stream(),
      createWriteStream(target, { flags: "wx" }),
    );
  }

  const packageJson = path.join(root, "package.json");

  const packageData = JSON.parse(
    await fs.readFile(packageJson, "utf8"),
  );

  if (
    !packageData ||
    typeof packageData !== "object" ||
    Array.isArray(packageData) ||
    !(
      packageData.dependencies?.remotion ||
      packageData.devDependencies?.remotion
    )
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
