import os

import boto3
from botocore.config import Config


def get_r2_client():
    account_id = os.environ.get("R2_ACCOUNT_ID")
    access_key = os.environ.get("R2_ACCESS_KEY_ID")
    secret_key = os.environ.get("R2_SECRET_ACCESS_KEY")

    if not all([account_id, access_key, secret_key]):
        raise RuntimeError("Konfigurasi Cloudflare R2 belum lengkap.")

    return boto3.client(
        "s3",
        endpoint_url=f"https://{account_id}.r2.cloudflarestorage.com",
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name="auto",
        config=Config(signature_version="s3v4"),
    )


def get_bucket():
    bucket = os.environ.get("R2_BUCKET_NAME")

    if not bucket:
        raise RuntimeError("R2_BUCKET_NAME belum dikonfigurasi.")

    return bucket


def upload_file(file_path: str, object_key: str, content_type: str):
    client = get_r2_client()
    client.upload_file(
        file_path,
        get_bucket(),
        object_key,
        ExtraArgs={"ContentType": content_type},
    )


def download_file(object_key: str, destination: str):
    client = get_r2_client()
    client.download_file(get_bucket(), object_key, destination)


def delete_file(object_key: str):
    client = get_r2_client()
    client.delete_object(Bucket=get_bucket(), Key=object_key)


def create_download_url(object_key: str, expires_in: int = 300):
    client = get_r2_client()
    return client.generate_presigned_url(
        "get_object",
        Params={
            "Bucket": get_bucket(),
            "Key": object_key,
        },
        ExpiresIn=expires_in,
    )


def create_upload_url(object_key: str, expires_in: int = 900):
    client = get_r2_client()
    return client.generate_presigned_url(
        "put_object",
        Params={
            "Bucket": get_bucket(),
            "Key": object_key,
            "ContentType": "video/mp4",
        },
        ExpiresIn=expires_in,
    )
