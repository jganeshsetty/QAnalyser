"""CloudFront canned-policy RSA-SHA1 signed download URL generator."""

from __future__ import annotations

import base64
import json
import re
import time
from urllib.parse import quote, urlencode

from qengine.storage import sanitize_object_key


def _cf_b64encode(raw: bytes) -> str:
    """Encode bytes using AWS CloudFront URL-safe base64 alphabet (+ -> -, = -> _, / -> ~)."""
    return (
        base64.b64encode(raw)
        .decode("ascii")
        .replace("+", "-")
        .replace("=", "_")
        .replace("/", "~")
    )


def sign_cloudfront_download_url(
    *,
    domain: str,
    key_pair_id: str,
    private_key_pem: str,
    object_key: str,
    file_name: str,
    content_type: str,
    expires_in: int = 3600,
    now_epoch: float | None = None,
) -> str:
    """Generate a CloudFront signed URL scoped to one S3 object key (1 TB/mo Always Free)."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa

    clean_domain = domain.strip().removeprefix("https://").removeprefix("http://").rstrip("/")
    clean_key = sanitize_object_key(object_key)
    encoded_path = "/".join(quote(seg, safe="-_.~") for seg in clean_key.split("/"))
    safe_name = re.sub(r"[^A-Za-z0-9._\- ]", "_", file_name)[:180] or "download"

    # Include response overrides in the resource URL so S3/CloudFront serves as an attachment.
    qs = urlencode(
        {
            "response-content-type": content_type,
            "response-content-disposition": f'attachment; filename="{safe_name}"',
        }
    )
    resource_url = f"https://{clean_domain}/{encoded_path}?{qs}"
    expires = int((time.time() if now_epoch is None else now_epoch) + max(60, expires_in))

    policy_json = json.dumps(
        {
            "Statement": [
                {
                    "Resource": resource_url,
                    "Condition": {"DateLessThan": {"AWS:EpochTime": expires}},
                }
            ]
        },
        separators=(",", ":"),
    ).encode("utf-8")

    key = serialization.load_pem_private_key(private_key_pem.encode("utf-8"), password=None)
    if not isinstance(key, rsa.RSAPrivateKey):
        raise ValueError("CloudFront signing key must be an RSA private key (PEM).")
    signature = key.sign(policy_json, padding.PKCS1v15(), hashes.SHA1())  # noqa: S303 (CloudFront protocol)

    return (
        f"{resource_url}"
        f"&Expires={expires}"
        f"&Signature={_cf_b64encode(signature)}"
        f"&Key-Pair-Id={quote(key_pair_id, safe='')}"
    )
