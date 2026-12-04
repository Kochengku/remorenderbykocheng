
import "dotenv/config";


import express, {
  type Request,
  type Response,
  type NextFunction,
} from "express";
import multer from "multer";
import path from "node:path";
import fs from "node:fs/promises";
import { timingSafeEqual } from "node:crypto";

import { makeDynamicRenderQueue } from "./dynamic-render-queue";

const PORT = Number(process.env.PORT || 3000);
const SECRET: string = process.env.RENDER_WORKER_SECRET || "";

if (SECRET.length < 32) {
  throw new Error("RENDER_WORKER_SECRET belum dikonfigurasi dengan benar.");
}

const app = express();

const root = process.cwd();
const uploadsDir = path.join(root, "uploads");
const jobsDir = path.join(root, "jobs");
const rendersDir = path.join(root, "renders");

async function main() {
  await Promise.all([
    fs.mkdir(uploadsDir, { recursive: true }),
    fs.mkdir(jobsDir, { recursive: true }),
    fs.mkdir(rendersDir, { recursive: true }),
  ]);

const queue = makeDynamicRenderQueue({
  jobsDir,
  uploadsDir,
  rendersDir,
  publicUrl: "",
});

const upload = multer({
  dest: uploadsDir,
  limits: {
    fileSize: 100 * 1024 * 1024,
    files: 1,
  },
  fileFilter: (_req, file, callback) => {
    if (!file.originalname.toLowerCase().endsWith(".zip")) {
      callback(new Error("Hanya file ZIP yang diperbolehkan."));
      return;
    }

    callback(null, true);
  },
});

function authenticate(
  req: Request,
  res: Response,
  next: NextFunction,
) {
  const apiKey = req.headers["x-api-key"];

  const authorization = req.headers.authorization || "";

  const supplied =
    typeof apiKey === "string"
      ? apiKey
      : authorization.startsWith("Bearer ")
        ? authorization.slice(7)
        : "";

  const expectedBuffer = Buffer.from(SECRET);
  const suppliedBuffer = Buffer.from(supplied);

  if (
    suppliedBuffer.length !== expectedBuffer.length ||
    !timingSafeEqual(suppliedBuffer, expectedBuffer)
  ) {
    res.status(401).json({ message: "Unauthorized" });
    return;
  }

  next();
}

app.get("/health", (_req, res) => {
  res.json({ status: "ok" });
});

app.use("/api", authenticate);
app.use(express.json({ limit: "16kb" }));

app.post("/api/renders", upload.single("project"), (req, res) => {
  if (!req.file) {
    res.status(400).json({
      message: "Upload file ZIP dengan field bernama project.",
    });
    return;
  }

  const compositionId =
    typeof req.body?.compositionId === "string"
      ? req.body.compositionId.trim()
      : undefined;

  if (compositionId && compositionId.length > 128) {
    void fs.rm(req.file.path, { force: true });
    res.status(400).json({ message: "Composition ID terlalu panjang." });
    return;
  }

  const job = queue.createJob({
    zipPath: req.file.path,
    compositionId: compositionId || undefined,
  });

  res.status(202).json({
    message: "Proyek masuk antrean render.",
    jobId: job.id,
    status: job.status,
  });
});

app.post("/api/renders/:jobId/font-choice", (req, res) => {
  const body = req.body || {};
  const mode = body.mode;
  const fallback = body.fallback;

  if (mode !== "download" && mode !== "system") {
    res.status(400).json({ message: "Pilihan mode font tidak valid." });
    return;
  }

  if (
    mode === "system" &&
    (typeof fallback !== "string" || fallback.length > 100)
  ) {
    res.status(400).json({ message: "Font pengganti tidak valid." });
    return;
  }

  const accepted = queue.submitFontChoice(req.params.jobId, {
    mode,
    fallback: mode === "system" ? fallback : undefined,
  });

  if (!accepted) {
    res.status(409).json({
      message: "Job tidak sedang menunggu pilihan font atau pilihan tidak tersedia.",
    });
    return;
  }

  res.status(202).json({
    message: "Pilihan font diterima. Render akan dilanjutkan.",
    jobId: req.params.jobId,
    status: "queued",
  });
});

app.get("/api/renders/:jobId", (req, res) => {
  const job = queue.getJob(req.params.jobId);

  if (!job) {
    res.status(404).json({ message: "Job tidak ditemukan." });
    return;
  }

  res.json(job);
});

app.get("/api/renders/:jobId/video", (req, res) => {
  const job = queue.getJob(req.params.jobId);

  if (!job || job.status !== "completed") {
    res.status(404).json({ message: "Video belum tersedia." });
    return;
  }

  const videoPath = path.join(rendersDir, `${job.id}.mp4`);

  res.download(videoPath, `${job.id}.mp4`);
});

app.use(
  (
    error: Error,
    _req: express.Request,
    res: express.Response,
    _next: express.NextFunction,
  ) => {
    console.error("API error:", error);

    res.status(400).json({
      message: error.message || "Terjadi kesalahan.",
    });
  },
);


  app.listen(PORT, "127.0.0.1", () => {
    console.info(`Dynamic RemoRender API berjalan di port ${PORT}`);
  });
}

main().catch((error) => {
  console.error("Gagal menjalankan server:", error);
  process.exit(1);
});
