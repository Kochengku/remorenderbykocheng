
import { spawn } from "node:child_process";
import fs from "node:fs/promises";
import path from "node:path";

const IMAGE = "remorender-sandbox:latest";
const RUNNER = path.resolve("server/sandbox-runner.mjs");
const FONT_VENDOR = path.resolve("server/vendor-google-fonts.mjs");

async function chownTree(directory: string): Promise<void> {
  await fs.chown(directory, 1000, 1000);

  const entries = await fs.readdir(directory, {
    withFileTypes: true,
  });

  for (const entry of entries) {
    const target = path.join(directory, entry.name);

    if (entry.isSymbolicLink()) {
      throw new Error("Symbolic link tidak diizinkan.");
    }

    if (entry.isDirectory()) {
      await chownTree(target);
    } else if (entry.isFile()) {
      await fs.chown(target, 1000, 1000);
    }
  }
}

function runDocker(
  args: string[],
  onLog?: (line: string) => void,
  onProgress?: (progress: number) => void,
): Promise<void> {
  return new Promise((resolve, reject) => {
    const child = spawn("docker", args, {
      stdio: ["ignore", "pipe", "pipe"],
    });

    let output = "";

    const handleData = (data: Buffer) => {
      const text = data.toString();
      output += text;

      if (output.length > 20000) {
        output = output.slice(-20000);
      }

      for (const line of text.split(/\r?\n/)) {
        if (line.trim()) {
          onLog?.(line);

          const match = line.match(/Render:\s*(\d+)%/);

          if (match) {
            onProgress?.(Number(match[1]));
          }
        }
      }
    };

    child.stdout.on("data", handleData);
    child.stderr.on("data", handleData);

    child.on("error", reject);

    child.on("close", (code) => {
      if (code === 0) {
        resolve();
      } else {
        reject(
          new Error(
            `Docker gagal dengan kode ${code}:\n${output}`,
          ),
        );
      }
    });
  });
}

export async function renderProjectInDocker({
  jobId,
  projectDir,
  rendersDir,
  compositionId,
  fontMode = "download",
  fontFallback = "Liberation Sans",
  onProgress,
  onLog,
}: {
  jobId: string;
  projectDir: string;
  rendersDir: string;
  compositionId?: string;
  fontMode?: "download" | "system";
  fontFallback?: string;
  onProgress?: (progress: number) => void;
  onLog?: (line: string) => void;
}): Promise<string> {
  if (!/^[a-f0-9-]{36}$/i.test(jobId)) {
    throw new Error("Job ID tidak valid.");
  }

  const project = path.resolve(projectDir);
  const outputFile = path.join(project, "output.mp4");
  const finalFile = path.join(rendersDir, `${jobId}.mp4`);

  await fs.access(path.join(project, "package.json"));
  await fs.access(RUNNER);
  await fs.access(FONT_VENDOR);

  await fs.mkdir(rendersDir, { recursive: true });
  await fs.rm(outputFile, { force: true });

  await chownTree(project);

  const commonArgs = [
    "--rm",
    "--memory=2g",
    "--cpus=2",
    "--shm-size=512m",
    "--pids-limit=256",
    "--user=1000:1000",
    "--cap-drop=ALL",
    "--security-opt=no-new-privileges",
    "--tmpfs",
    "/tmp:rw,nosuid,size=512m",
    "-v",
    `${project}:/workspace`,
    "-w",
    "/workspace",
    IMAGE,
  ];

  onLog?.("Menginstal dependency proyek...");

  await runDocker(
    [
      "run",
      ...commonArgs.slice(0, 0),
      "--rm",
      "--memory=2g",
      "--cpus=2",
      "--shm-size=512m",
      "--pids-limit=256",
      "--user=1000:1000",
      "--cap-drop=ALL",
      "--security-opt=no-new-privileges",
      "--network=bridge",
      "--tmpfs",
      "/tmp:rw,nosuid,size=512m",
      "-v",
      `${project}:/workspace`,
      "-v",
      `${FONT_VENDOR}:/tmp/vendor-google-fonts.mjs:ro`,
      "-w",
      "/workspace",
      "-e",
      `FONT_MODE=${fontMode}`,
      "-e",
      `FONT_FALLBACK=${fontFallback}`,
      IMAGE,
      "bash",
      "-lc",
      'set -e; if [ -f package-lock.json ]; then npm ci --include=dev --no-audit --no-fund; else npm install --include=dev --no-audit --no-fund; fi; node /tmp/vendor-google-fonts.mjs; ./node_modules/.bin/remotion browser ensure',
    ],
    onLog,
  );

  onLog?.("Memulai render di Docker sandbox...");

  const renderArgs = [
    "run",
    "--rm",
    "--memory=2g",
    "--cpus=2",
    "--shm-size=512m",
    "--pids-limit=256",
    "--user=1000:1000",
    "--cap-drop=ALL",
    "--security-opt=no-new-privileges",
    "--network=none",
    "--tmpfs",
    "/tmp:rw,nosuid,size=512m",
    "-v",
    `${project}:/workspace`,
    "-v",
    `${RUNNER}:/workspace/sandbox-runner.mjs:ro`,
    "-w",
    "/workspace",
  ];

  if (compositionId) {
    renderArgs.push("-e", `COMPOSITION_ID=${compositionId}`);
  }

  renderArgs.push(
    IMAGE,
    "node",
    "sandbox-runner.mjs",
  );

  await runDocker(renderArgs, onLog, onProgress);

  const stat = await fs.stat(outputFile);

  if (!stat.isFile() || stat.size === 0) {
    throw new Error("File hasil render tidak valid.");
  }

  await fs.chown(outputFile, 0, 0);
  await fs.rename(outputFile, finalFile);

  onLog?.("Render selesai.");

  return finalFile;
}
