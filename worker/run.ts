import fs from "node:fs";
import fsp from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { spawn } from "node:child_process";
import { pipeline } from "node:stream/promises";
import { Readable } from "node:stream";

import { extractProject } from "../server/project-extractor";

const API_URL = process.env.API_URL?.replace(/\/+$/, "");
const CALLBACK_SECRET = process.env.WORKER_CALLBACK_SECRET;
const JOB_ID = process.env.JOB_ID || "";
const COMPOSITION_ID = process.env.COMPOSITION_ID || "";

const IMAGE = "remorender-sandbox:latest";

async function makeWritableTree(target: string): Promise<void> {
  const entries = await fsp.readdir(target, { withFileTypes: true });

  for (const entry of entries) {
    const fullPath = path.join(target, entry.name);

    if (entry.isSymbolicLink()) {
      throw new Error(`Symbolic link tidak diizinkan: ${fullPath}`);
    }

    if (entry.isDirectory()) {
      await makeWritableTree(fullPath);
      await fsp.chmod(fullPath, 0o777);
    } else {
      const stat = await fsp.stat(fullPath);
      await fsp.chmod(fullPath, (stat.mode & 0o111) | 0o666);
    }
  }

  await fsp.chmod(target, 0o777);
}

if (!API_URL || !CALLBACK_SECRET || !JOB_ID) {
  throw new Error("Konfigurasi worker belum lengkap.");
}

if (!/^[a-f0-9-]{36}$/i.test(JOB_ID)) {
  throw new Error("Job ID tidak valid.");
}

const headers = {
  Authorization: `Bearer ${CALLBACK_SECRET}`,
  "Content-Type": "application/json",
};

let leaseToken: string | undefined;
let heartbeatTimer: ReturnType<typeof setInterval> | undefined;
let heartbeatInFlight = false;
let currentStatus = "extracting";
let currentProgress = 1;
let currentMessage = "Worker aktif.";

function startHeartbeat() {
  heartbeatTimer = setInterval(async () => {
    if (!leaseToken || heartbeatInFlight) return;

    heartbeatInFlight = true;
    try {
      await apiPost("/internal/worker/update", {
        job_id: JOB_ID,
        status: currentStatus,
        progress: currentProgress,
        message: currentMessage,
      });
      console.log("Worker lease diperpanjang.");
    } catch (error) {
      console.error("Heartbeat gagal:", error);
    } finally {
      heartbeatInFlight = false;
    }
  }, 5 * 60 * 1000);

  heartbeatTimer.unref?.();
}

function stopHeartbeat() {
  if (heartbeatTimer) clearInterval(heartbeatTimer);
  heartbeatTimer = undefined;
}

async function apiPost(endpoint: string, body: unknown = {}) {
  const response = await fetch(`${API_URL}${endpoint}`, {
    method: "POST",
    headers: {
      ...headers,
      ...(leaseToken ? { "X-Worker-Lease": leaseToken } : {}),
    },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(30000),
  });

  if (!response.ok) {
    throw new Error(
      `API ${endpoint} gagal: ${response.status} ${await response.text()}`,
    );
  }

  return response.json();
}

async function update(
  status: string,
  progress: number,
  message: string,
  extra: Record<string, unknown> = {},
) {
  currentStatus = status;
  currentProgress = progress;
  currentMessage = message;

  await apiPost("/internal/worker/update", {
    job_id: JOB_ID,
    status,
    progress,
    message,
    ...extra,
  });
}

function run(
  command: string,
  args: string[],
  onLine?: (line: string) => void,
): Promise<void> {
  return new Promise((resolve, reject) => {
    const child = spawn(command, args, {
      stdio: ["ignore", "pipe", "pipe"],
    });

    let output = "";

    const consume = (data: Buffer) => {
      const text = data.toString();
      output = (output + text).slice(-20000);

      for (const line of text.split(/\r?\n/)) {
        if (line.trim()) {
          console.log(line);
          onLine?.(line);
        }
      }
    };

    child.stdout.on("data", consume);
    child.stderr.on("data", consume);
    child.on("error", reject);

    child.on("close", (code) => {
      if (code === 0) {
        resolve();
      } else {
        reject(new Error(`${command} gagal (${code}):\n${output}`));
      }
    });
  });
}

async function main() {
  const claim = await apiPost(
    `/internal/worker/claim?job_id=${encodeURIComponent(JOB_ID)}`,
  ) as { lease_token: string };

  if (!claim.lease_token) {
    throw new Error("API tidak memberikan worker lease token.");
  }

  leaseToken = claim.lease_token;
  startHeartbeat();

  const workDir = await fsp.mkdtemp(
    path.join(os.tmpdir(), "remorender-"),
  );

  const zipPath = path.join(workDir, "project.zip");
  const projectDir = path.join(workDir, "project");
  const outputFile = path.join(projectDir, "output.mp4");
  const runnerPath = path.resolve("server/sandbox-runner.mjs");

  try {
    await update("extracting", 1, "Mengunduh proyek dari penyimpanan...");

    const download = await apiPost(
      `/internal/worker/download-url?job_id=${encodeURIComponent(JOB_ID)}`,
    ) as { download_url: string };

    const downloadResponse = await fetch(download.download_url, {
      signal: AbortSignal.timeout(300000),
    });

    if (!downloadResponse.ok || !downloadResponse.body) {
      throw new Error("Gagal mengunduh ZIP proyek.");
    }

    await pipeline(
      Readable.fromWeb(downloadResponse.body as never),
      fs.createWriteStream(zipPath),
    );

    await update("extracting", 5, "Memvalidasi dan mengekstrak proyek...");

    await extractProject(zipPath, projectDir);

    await fsp.chmod(projectDir, 0o755);

    await makeWritableTree(projectDir);

    await update("installing", 10, "Membangun Docker sandbox...");

    await run("docker", [
      "build",
      "-f",
      "Dockerfile.sandbox",
      "-t",
      IMAGE,
      ".",
    ]);

    await update("installing", 15, "Menginstal dependency proyek...");

    await run("docker", [
      "run",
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
      `${projectDir}:/workspace`,
      "-w",
      "/workspace",
      IMAGE,
      "bash",
      "-lc",
      "set -e; if [ -f package-lock.json ]; then npm ci --include=dev --no-audit --no-fund; else npm install --include=dev --no-audit --no-fund; fi; ./node_modules/.bin/remotion browser ensure",
    ]);

    await update("in-progress", 20, "Memulai render Remotion...");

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
      `${projectDir}:/workspace`,
      "-v",
      `${runnerPath}:/workspace/sandbox-runner.mjs:ro`,
      "-w",
      "/workspace",
    ];

    if (COMPOSITION_ID) {
      renderArgs.push("-e", `COMPOSITION_ID=${COMPOSITION_ID}`);
    }

    renderArgs.push(IMAGE, "node", "sandbox-runner.mjs");

    let lastProgress = 20;
    let progressQueue = Promise.resolve();

    await run("docker", renderArgs, (line) => {
      const bundling = line.match(/Bundling:\s*(\d+)%/);
      const rendering = line.match(/Render:\s*(\d+)%/);

      let progress = lastProgress;
      let message = "";

      if (bundling) {
        const value = Number(bundling[1]);
        progress = 20 + Math.round(value * 0.15);
        message = `Menyiapkan composition: ${value}%`;
      } else if (rendering) {
        const value = Number(rendering[1]);
        progress = 35 + Math.round(value * 0.55);
        message = `Rendering: ${value}%`;
      }

      if (message && progress > lastProgress) {
        lastProgress = progress;
        progressQueue = progressQueue.then(() =>
          update("in-progress", progress, message)
        );
      }
    });

    await progressQueue;

    const stat = await fsp.stat(outputFile);

    if (!stat.isFile() || stat.size === 0) {
      throw new Error("Hasil render kosong atau tidak valid.");
    }

    await update("in-progress", 92, "Mengunggah video ke penyimpanan...");

    const upload = await apiPost(
      `/internal/worker/upload-url?job_id=${encodeURIComponent(JOB_ID)}`,
    ) as { upload_url: string; video_key: string };

    await run("curl", [
      "--fail",
      "--silent",
      "--show-error",
      "--request",
      "PUT",
      "--header",
      "Content-Type: video/mp4",
      "--upload-file",
      outputFile,
      "--max-time",
      "600",
      upload.upload_url,
    ]);

    await update("completed", 100, "Render selesai.", {
      video_key: upload.video_key,
    });

    console.log("JOB COMPLETED:", JOB_ID);
  } finally {
    stopHeartbeat();

    try {
      await run("docker", [
        "run",
        "--rm",
        "--user=1000:1000",
        "--network=none",
        "-v",
        `${projectDir}:/workspace`,
        IMAGE,
        "bash",
        "-lc",
        "rm -rf /workspace/node_modules",
      ]);
    } catch (cleanupError) {
      console.error("Pembersihan node_modules gagal:", cleanupError);
    }

    await fsp.rm(workDir, { recursive: true, force: true });
  }
}

main().catch(async (error) => {
  console.error(error);

  if (leaseToken) {
    try {
      await update("failed", 0, "Render gagal.", {
        error: String(error).slice(0, 2000),
      });
    } catch (callbackError) {
      console.error("Gagal mengirim status kegagalan:", callbackError);
    }
  } else {
    console.error("Worker tidak memiliki lease; status job tidak diubah.");
  }

  process.exitCode = 1;
});
