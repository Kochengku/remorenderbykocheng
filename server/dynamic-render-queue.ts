
import { randomUUID } from "node:crypto";
import path from "node:path";
import fs from "node:fs/promises";

import { extractProject } from "./project-extractor";
import { renderProjectInDocker } from "./docker-render";

export type DynamicJob = {
  id: string;
  status: "queued" | "extracting" | "installing" | "in-progress" | "completed" | "failed";
  progress: number;
  message: string;
  videoUrl?: string;
  error?: string;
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

  let queue: Promise<void> = Promise.resolve();

  async function processJob(jobId: string, zipPath: string) {
    const job = jobs.get(jobId);

    if (!job) return;

    const projectDir = path.join(jobsDir, jobId);

    try {
      job.status = "extracting";
      job.message = "Mengekstrak proyek ZIP...";

      await extractProject(zipPath, projectDir);

      job.status = "installing";
      job.message = "Menyiapkan dependency proyek...";

      const outputPath = await renderProjectInDocker({
        jobId,
        projectDir,
        rendersDir,
        compositionId: job.compositionId,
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

      await fs.rm(zipPath, { force: true });
      await fs.rm(projectDir, { recursive: true, force: true });
    } catch (error) {
      console.error(`[${jobId}]`, error);

      job.status = "failed";
      job.message = "Render gagal.";
      job.error =
        error instanceof Error ? error.message : String(error);

      await fs.rm(zipPath, { force: true }).catch(() => {});
      await fs.rm(projectDir, { recursive: true, force: true }).catch(() => {});
    }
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

    queue = queue
      .then(() => processJob(id, zipPath))
      .catch((error) => {
        console.error("Queue error:", error);
      });

    return job;
  }

  function getJob(id: string) {
    return jobs.get(id);
  }

  return {
    createJob,
    getJob,
    jobs,
  };
}
