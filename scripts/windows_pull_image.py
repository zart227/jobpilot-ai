"""Download a Docker Hub image on the host and write a `docker load`-compatible tar.

Works around the corporate TLS interception that breaks Go's X.509 parser in the
Docker daemon (duplicate extension OID 2.5.29.35). Uses Python's TLS stack with
certificate verification disabled for the registry endpoints only.

Usage: python scripts/windows_pull_image.py <image[:tag]> <output.tar>
"""

from __future__ import annotations

import gzip
import json
import os
import shutil
import ssl
import sys
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request

REGISTRY = "https://mirror.gcr.io"
AUTH = "https://auth.docker.io/token?service=registry.docker.io&scope=repository:{repo}:pull"
ACCEPT = ", ".join(
    [
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    ]
)

SSL_CTX = ssl._create_unverified_context()
OPENERS = {
    "auth": urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=SSL_CTX),
    ),
    "blob": urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=SSL_CTX),
        type("NoRedirect", (urllib.request.HTTPRedirectHandler,), {"redirect_request": lambda *a, **k: None})(),
    ),
}


def split_image(image: str) -> tuple[str, str, str]:
    if "@" in image:
        name, ref = image.split("@", 1)
        tag = ref
    elif ":" in image.rsplit("/", 1)[-1]:
        name, tag = image.rsplit(":", 1)
    else:
        name, tag = image, "latest"
    if "/" not in name:
        repo = f"library/{name}"
    else:
        repo = name
    return repo, tag, image


def fetch_token(repo: str) -> str:
    # mirror.gcr.io serves public Docker Hub images anonymously.
    return ""


def request(url: str, token: str | None = None, accept: str = "*/*", opener=None):
    req = urllib.request.Request(url)
    req.add_header("Accept", accept)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    return (opener or OPENERS["auth"]).open(req, timeout=300)


def urlparse_quote(value: str) -> str:
    return urllib.parse.quote(value, safe="/")


def get_manifest(repo: str, ref: str, token: str) -> tuple[dict, str]:
    url = f"{REGISTRY}/v2/{repo}/manifests/{ref}"
    try:
        with request(url, token, ACCEPT) as r:
            data = json.load(r)
            media_type = r.headers.get("Content-Type", data.get("mediaType", ""))
    except urllib.error.HTTPError:
        # Some registries need a separate token for digest refs; v2 refs are fine otherwise.
        raise
    if "manifests" in data:
        chosen = None
        for m in data["manifests"]:
            p = m.get("platform", {})
            if p.get("os") == "linux" and p.get("architecture") in ("amd64", "x86_64"):
                chosen = m
                break
        if chosen is None:
            raise RuntimeError(f"No linux/amd64 manifest in index for {repo}:{ref}")
        return get_manifest(repo, chosen["digest"], token)
    return data, media_type


def open_blob(repo: str, digest: str, token: str):
    url = f"{REGISTRY}/v2/{repo}/blobs/{digest}"
    try:
        resp = request(url, token, opener=OPENERS["blob"])
    except urllib.error.HTTPError as exc:
        if exc.code not in (301, 302, 303, 307, 308):
            raise
        location = urllib.parse.urljoin(url, exc.headers["Location"])
        exc.close()
        resp = urllib.request.urlopen(
            urllib.request.Request(location), timeout=300, context=SSL_CTX
        )
    if resp.status in (301, 302, 303, 307, 308):
        location = urllib.parse.urljoin(url, resp.headers["Location"])
        resp.close()
        resp = urllib.request.urlopen(
            urllib.request.Request(location), timeout=300, context=SSL_CTX
        )
    return resp


def download_blob(repo: str, digest: str, token: str, dest: str) -> None:
    with open_blob(repo, digest, token) as r, open(dest, "wb") as f:
        shutil.copyfileobj(r, f, length=1024 * 1024)


def convert_layer(src: str, dest: str) -> None:
    with open(src, "rb") as f:
        magic = f.read(2)
    if magic == b"\x1f\x8b":
        with gzip.open(src, "rb") as gz, open(dest, "wb") as out:
            shutil.copyfileobj(gz, out, length=1024 * 1024)
        os.remove(src)
    else:
        os.replace(src, dest)


def build_tar(image: str, output: str) -> None:
    repo, tag, full = split_image(image)
    print(f"[pull] {full} -> repo={repo} tag={tag}", flush=True)
    token = fetch_token(repo)
    manifest, media_type = get_manifest(repo, tag, token)
    config_digest = manifest["config"]["digest"]
    layers = manifest["layers"]
    workdir = tempfile.mkdtemp(prefix="jobpilot-image-")
    try:
        config_blob = os.path.join(workdir, "config.json")
        download_blob(repo, config_digest, token, config_blob)
        layer_files = []
        for i, layer in enumerate(layers):
            digest = layer["digest"]
            display = layer.get("size", 0) / (1024 * 1024)
            print(f"  layer {i + 1}/{len(layers)} {digest[7:19]} ({display:.1f} MB)", flush=True)
            base = os.path.join(workdir, digest.split(":", 1)[1])
            download_blob(repo, digest, token, base + ".bin")
            convert_layer(base + ".bin", base + ".tar")
            layer_files.append((digest, base + ".tar"))

        config_hex = config_digest.split(":", 1)[1]
        config_name = f"{config_hex}.json"
        manifest_json = [
            {
                "Config": config_name,
                "RepoTags": [full],
                "Layers": [f"{d.split(':', 1)[1]}/layer.tar" for d, _ in layer_files],
            }
        ]

        with tarfile.open(output, "w", format=tarfile.PAX_FORMAT) as tar:
            tar.add(config_blob, arcname=config_name)
            for digest, path in layer_files:
                arc = f"{digest.split(':', 1)[1]}/layer.tar"
                tar.add(path, arcname=arc)
            mpath = os.path.join(workdir, "manifest.json")
            with open(mpath, "w", encoding="utf-8") as f:
                json.dump(manifest_json, f)
            tar.add(mpath, arcname="manifest.json")
        print(f"[done] {full} -> {output}", flush=True)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(__doc__)
        raise SystemExit(2)
    build_tar(sys.argv[1], sys.argv[2])
