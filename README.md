# RemoRender

RemoRender adalah layanan rendering video berbasis Remotion. Pengguna dapat mengirim proyek Remotion dalam format ZIP melalui API, memantau proses rendering, dan mengambil hasil video MP4.

## Fitur

- Upload proyek Remotion dalam format ZIP.
- Deteksi entry point Remotion otomatis.
- Pemilihan composition melalui API.
- Rendering menggunakan Docker sandbox.
- Isolasi container saat rendering.
- Progress dan status pekerjaan.
- Download hasil MP4.
- API key authentication.
- Batas ukuran dan keamanan ekstraksi ZIP.

## Teknologi

- Node.js 22
- TypeScript
- Express 5
- Remotion 4
- Docker
- Nginx
- Let's Encrypt

## Struktur Proyek

\`\`\`text
remorender/
├── remotion/                  # Contoh proyek Remotion
├── server/
│   ├── dynamic-index.ts       # Server API aktif
│   ├── dynamic-render-queue.ts
│   ├── docker-render.ts
│   ├── project-extractor.ts
│   ├── sandbox-runner.mjs
│   ├── index.ts               # Server versi lama
│   └── render-queue.ts        # Queue versi lama
├── .agents/                   # Dokumentasi dan skill Remotion
├── Dockerfile                 # Dockerfile versi lama
├── Dockerfile.sandbox         # Docker sandbox aktif
├── .env.example
├── .gitignore
├── package.json
└── README.md
\`\`\`

## Persyaratan VPS

Disarankan menggunakan:

- Debian 12
- Node.js 22
- npm
- Docker Engine
- Nginx
- Domain dengan DNS A record menuju IP VPS
- RAM minimal 4 GB

## Instalasi dari Nol

### 1. Update sistem

\`\`\`bash
apt update && apt upgrade -y
apt install -y curl git unzip nano ca-certificates gnupg screen
\`\`\`

### 2. Install Node.js 22

\`\`\`bash
curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
apt install -y nodejs
\`\`\`

Verifikasi:

\`\`\`bash
node -v
npm -v
\`\`\`

### 3. Install Docker

\`\`\`bash
apt install -y docker.io
systemctl enable --now docker
\`\`\`

Verifikasi:

\`\`\`bash
docker --version
docker info
\`\`\`

### 4. Clone repository

\`\`\`bash
git clone REPOSITORY_GITHUB_ANDA.git /opt/remorender
cd /opt/remorender
\`\`\`

### 5. Install dependency

\`\`\`bash
npm ci
\`\`\`

### 6. Konfigurasi environment

\`\`\`bash
cp .env.example .env
nano .env
\`\`\`

Isi konfigurasi:

\`\`\`env
PORT=3000
RENDER_WORKER_SECRET=GANTI_DENGAN_SECRET_RANDOM
\`\`\`

Buat secret acak menggunakan:

\`\`\`bash
openssl rand -hex 32
\`\`\`

Gunakan hasilnya sebagai `RENDER_WORKER_SECRET`.

Lindungi file:

\`\`\`bash
chmod 600 .env
\`\`\`

PENTING: Jangan pernah mengunggah `.env` ke GitHub.

### 7. Build Docker sandbox

\`\`\`bash
docker build -f Dockerfile.sandbox -t remorender-sandbox:latest .
\`\`\`

Image ini digunakan untuk menjalankan proyek Remotion secara terisolasi.

### 8. Jalankan server

\`\`\`bash
npm start
\`\`\`

Server berjalan pada:

\`\`\`text
http://127.0.0.1:3000
\`\`\`

Untuk menjalankan di background menggunakan Screen:

\`\`\`bash
screen -S remorender
cd /opt/remorender
npm start
\`\`\`

Tekan `Ctrl+A`, kemudian `D` untuk keluar tanpa menghentikan server.

Membuka kembali:

\`\`\`bash
screen -r remorender
\`\`\`

## Konfigurasi Nginx

Buat konfigurasi:

\`\`\`bash
nano /etc/nginx/sites-available/remorender
\`\`\`

Isi:

\`\`\`nginx
server {
    listen 80;
    listen [::]:80;
    server_name DOMAIN_ANDA;

    location / {
        proxy_pass http://127.0.0.1:3000;
        proxy_http_version 1.1;

        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;

        client_max_body_size 110M;
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
    }
}
\`\`\`

Aktifkan:

\`\`\`bash
ln -s /etc/nginx/sites-available/remorender /etc/nginx/sites-enabled/remorender
nginx -t
systemctl reload nginx
\`\`\`

Pastikan DNS domain sudah diarahkan ke IP VPS.

## HTTPS dengan Certbot

\`\`\`bash
apt install -y certbot python3-certbot-nginx
certbot --nginx -d DOMAIN_ANDA
\`\`\`

Pilih redirect HTTP ke HTTPS jika ditawarkan.

Verifikasi:

\`\`\`bash
certbot renew --dry-run
\`\`\`

## API

Semua endpoint `/api` membutuhkan API key.

Header autentikasi:

\`\`\`text
x-api-key: SECRET_ANDA
\`\`\`

Alternatif:

\`\`\`text
Authorization: Bearer SECRET_ANDA
\`\`\`

### Health Check

\`\`\`http
GET /health
\`\`\`

### Membuat render

\`\`\`http
POST /api/renders
Content-Type: multipart/form-data
\`\`\`

Parameter:

- `project`: file ZIP proyek Remotion.
- `compositionId`: opsional, ID composition yang ingin dirender.

Contoh:

\`\`\`bash
curl -X POST https://DOMAIN_ANDA/api/renders \
  -H "x-api-key: SECRET_ANDA" \
  -F "project=@project.zip" \
  -F "compositionId=MyComposition"
\`\`\`

Server mengembalikan job ID untuk pemantauan.

### Memeriksa status

\`\`\`http
GET /api/renders/JOB_ID
\`\`\`

### Mengambil video

\`\`\`http
GET /api/renders/JOB_ID/video
\`\`\`

Gunakan header API key yang sama.

## Batas Keamanan

Ekstraksi ZIP memiliki batas:

- Maksimal 3.000 file.
- Maksimal 100 MB per file.
- Maksimal 500 MB total hasil ekstraksi.
- Mencegah path traversal.
- Hanya file biasa dan direktori yang diizinkan.
- Proyek wajib memiliki `package.json` dengan dependency Remotion.

Docker sandbox menggunakan pembatasan resource dan isolasi container.

## Pengelolaan Server

Melihat session:

\`\`\`bash
screen -ls
\`\`\`

Membuka session:

\`\`\`bash
screen -r remorender
\`\`\`

Menghentikan server: masuk ke session dan tekan `Ctrl+C`.

Menjalankan ulang:

\`\`\`bash
cd /opt/remorender
screen -S remorender
npm start
\`\`\`

## Troubleshooting

### Port 3000 sudah digunakan

\`\`\`bash
ss -tulpn | grep 3000
\`\`\`

### Periksa log worker

Masuk ke Screen:

\`\`\`bash
screen -r remorender
\`\`\`

### Periksa Docker

\`\`\`bash
docker ps -a
docker images
docker info
\`\`\`

### Periksa Nginx

\`\`\`bash
nginx -t
systemctl status nginx
journalctl -u nginx -n 100
\`\`\`

### Chrome Headless Shell gagal diunduh

Pastikan DNS dan koneksi VPS ke `storage.googleapis.com` berfungsi. Ulangi build atau proses browser setup setelah koneksi pulih.

## Migrasi ke VPS Baru

1. Install Debian 12, Node.js 22, Docker, dan Nginx.
2. Clone repository GitHub.
3. Jalankan `npm ci`.
4. Buat `.env` baru dengan secret yang aman.
5. Build ulang Docker sandbox.
6. Konfigurasikan DNS domain.
7. Konfigurasikan Nginx.
8. Pasang HTTPS dengan Certbot.
9. Jalankan `npm start` menggunakan Screen.

File `.env`, hasil render, dan data runtime tidak disimpan di GitHub. Pindahkan secara terpisah jika memang diperlukan.

## Lisensi

Proyek ini bersifat privat. Dependency Remotion tetap mengikuti ketentuan lisensi masing-masing.


---

## Credits & Developer

**RemoRender** is developed and maintained by:

### Kocheng's
**Sahabat AI Nusantara**

Built with passion, powered by technology.

© 2026 Kocheng's. All Rights Reserved.

Special thanks to the Remotion team and open-source community for the tools and technologies that make this project possible.

---
