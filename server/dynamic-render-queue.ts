import { randomUUID } from "node:crypto";
import path from "node:path";
import fs from "node:fs/promises";

import { extractProject } from "./project-extractor";
import { renderProjectInDocker } from "./docker-render";

const FALLBACK_FONTS = [
  "Liberation Sans",
  "Liberation Serif",
  "DejaVu Sans",
  "DejaVu Serif",
  "DejaVu Sans Mono",
] as const;

type FontMode = "download" | "system";

type FontChoice = {
  mode: FontMode;
  fallback?: string;
};

export type DynamicJob = {
  id: string;
  status:
    | "queued"
    | "extracting"
    | "installing"
    | "in-progress"
    | "awaiting-font-choice"
    | "completed"
    | "failed";
  progress: number;
  message: string;
  videoUrl?: string;
  error?: string;
  fontError?: string;
  fontChoices?: {
    modes: FontMode[];
    fallbackFonts: string[];
  };
  compositionId?: string;
  createdAt: string;
  completedAt?: string;
};

export function makeDynamicRenderQueue({
  jobsDir,
  uploadsDir,
  rendersDir,
  publicUrl,
}: {
  jobsDir: string;
  uploadsDir: string;
  rendersDir: string;
  publicUrl: string;
}) {
  const jobs = new Map<string, DynamicJob>();
  const zipPaths = new Map<string, string>();

  let queue: Promise<void> = Promise.resolve();

  async function processJob(
    jobId: string,
    zipPath: string,
    fontChoice: FontChoice = { mode: "download" },
  ) {
    const job = jobs.get(jobId);
    if (!job) return;

    const projectDir = path.join(jobsDir, jobId);

    try {
      job.status = "extracting";
      job.progress = 0;
      job.message = "Mengekstrak proyek ZIP...";

      await fs.rm(projectDir, { recursive: true, force: true });
      await extractProject(zipPath, projectDir);

      job.status = "installing";
      job.message =
        fontChoice.mode === "system"
          ? `Menyiapkan proyek dengan font ${fontChoice.fallback}...`
          : "Menyiapkan dependency dan mengunduh font...";

      const outputPath = await renderProjectInDocker({
        jobId,
        projectDir,
        rendersDir,
        compositionId: job.compositionId,
        fontMode: fontChoice.mode,
        fontFallback: fontChoice.fallback || "Liberation Sans",
        onProgress: (progress) => {
          job.status = "in-progress";
          job.progress = progress;
          job.message = `Rendering ${progress}%`;
        },
        onLog: (line) => {
          console.info(`[${jobId}] ${line}`);
        },
      });

      const stat = await fs.stat(outputPath);

      if (!stat.size) {
        throw new Error("Hasil video kosong.");
      }

      job.status = "completed";
      job.progress = 100;
      job.message = "Render selesai.";
      job.videoUrl = `/api/renders/${jobId}/video`;
      job.completedAt = new Date().toISOString();
      job.fontError = undefined;
      job.fontChoices = undefined;

      zipPaths.delete(jobId);
      await fs.rm(zipPath, { force: true });
      await fs.rm(projectDir, { recursive: true, force: true });
    } catch (error) {
      console.error(`[${jobId}]`, error);

      const message =
        error instanceof Error ? error.message : String(error);

      if (
        fontChoice.mode === "download" &&
        (
          message.includes("FONT_EXTERNAL_DOWNLOAD_FAILED") ||
          (
            /fonts\\.(gstatic|googleapis)\\.com/i.test(message) &&
            /ERR_INTERNET_DISCONNECTED|ERR_NAME_NOT_RESOLVED|ERR_CONNECTION|net::ERR_/i.test(message)
          )
        )
      ) {
        job.status = "awaiting-font-choice";
        job.message = "Unduhan Google Fonts gagal. Pilih cara penggunaan font untuk melanjutkan.";
        job.fontError = message
          .replace("FONT_EXTERNAL_DOWNLOAD_FAILED", "")
          .trim();
        job.fontChoices = {
          modes: ["download", "system"],
          fallbackFonts: [...FALLBACK_FONTS],
        };

        // ZIP dan folder proyek sengaja dipertahankan.
        return;
      }

      job.status = "failed";
      job.message = "Render gagal.";
      job.error = message;
      job.fontError = undefined;
      job.fontChoices = undefined;

      zipPaths.delete(jobId);
      await fs.rm(zipPath, { force: true }).catch(() => {});
      await fs.rm(projectDir, { recursive: true, force: true }).catch(() => {});
    }
  }

  function enqueue(
    jobId: string,
    zipPath: string,
    choice: FontChoice,
  ) {
    queue = queue
      .then(() => processJob(jobId, zipPath, choice))
      .catch((error) => {
        console.error("Queue error:", error);
      });
  }

  function createJob({
    zipPath,
    compositionId,
  }: {
    zipPath: string;
    compositionId?: string;
  }) {
    const id = randomUUID();

    const job: DynamicJob = {
      id,
      status: "queued",
      progress: 0,
      message: "Menunggu antrean...",
      compositionId,
      createdAt: new Date().toISOString(),
    };

    jobs.set(id, job);
    zipPaths.set(id, zipPath);

    enqueue(id, zipPath, { mode: "download" });

    return job;
  }

  function submitFontChoice(
    jobId: string,
    choice: FontChoice,
  ): boolean {
    const job = jobs.get(jobId);
    const zipPath = zipPaths.get(jobId);

    if (
      !job ||
      job.status !== "awaiting-font-choice" ||
      !zipPath
    ) {
      return false;
    }

    if (choice.mode === "system") {
      if (
        !choice.fallback ||
        !FALLBACK_FONTS.includes(
          choice.fallback as (typeof FALLBACK_FONTS)[number],
        )
      ) {
        return false;
      }
    } else if (choice.mode !== "download") {
      return false;
    }

    job.status = "queued";
    job.message =
      choice.mode === "download"
        ? "Mencoba mengunduh Google Fonts kembali..."
        : `Menggunakan font lokal ${choice.fallback}...`;
    job.fontError = undefined;
    job.fontChoices = undefined;

    enqueue(jobId, zipPath, choice);
    return true;
  }

  function getJob(id: string) {
    return jobs.get(id);
  }

  return {
    createJob,
    getJob,
    submitFontChoice,
    jobs,
  };
}
