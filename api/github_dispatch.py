import os

import httpx


async def dispatch_render(
    job_id: str,
    zip_key: str,
    composition_id: str | None = None,
):
    token = os.environ.get("GITHUB_TOKEN")
    repository = os.environ.get("GITHUB_REPOSITORY")
    workflow = os.environ.get("GITHUB_WORKFLOW", "render.yml")
    ref = os.environ.get("GITHUB_REF", "main")

    if not token or not repository:
        raise RuntimeError("Konfigurasi GitHub Actions belum lengkap.")

    url = (
        f"https://api.github.com/repos/{repository}"
        f"/actions/workflows/{workflow}/dispatches"
    )

    payload = {
        "ref": ref,
        "inputs": {
            "job_id": job_id,
            "zip_key": zip_key,
            "composition_id": composition_id or "",
        },
    }

    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }

    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(url, headers=headers, json=payload)

    if response.status_code != 204:
        raise RuntimeError(
            f"Gagal menjalankan GitHub Actions: "
            f"{response.status_code} {response.text[:500]}"
        )
