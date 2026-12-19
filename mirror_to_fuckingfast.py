import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)


def fetch_text(url: str, referer: str | None = None) -> str:
    headers = {"User-Agent": UA}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read().decode("utf-8", "ignore")


def resolve_hubcloud_to_fsl(hubcloud_url: str) -> str:
    html = fetch_text(hubcloud_url)
    m = re.search(r"var\s+url\s*=\s*['\"]([^'\"]+)['\"]", html) or re.search(
        r"""href=["'](https?://[^"']*gamerxyt[^"']+)["']""", html, re.I
    )
    if not m:
        raise RuntimeError(f"Could not find HubCloud mirror URL on {hubcloud_url}")
    mirror_url = m.group(1).replace("&amp;", "&")
    mirror_html = fetch_text(mirror_url, referer=hubcloud_url)
    fsl_m = re.search(
        r"""href=["'](https?://[^"']*r2\.cloudflarestorage\.com[^"']+)["']""",
        mirror_html,
        re.I,
    )
    if not fsl_m:
        raise RuntimeError(f"FSL Server (r2.cloudflarestorage.com) link not found on {mirror_url}")
    return fsl_m.group(1).replace("&amp;", "&")


def resolve_source_to_fsl(source_url: str) -> str:
    if "r2.cloudflarestorage.com" in source_url:
        return source_url
    if "hubcloud." in source_url:
        return resolve_hubcloud_to_fsl(source_url)
    if "/cloud/" in source_url and "filesdl." in source_url:
        html = fetch_text(source_url)
        hc_m = re.search(
            r"""href=["'](https?://[^"']*hubcloud[^"']+)["']""", html, re.I
        )
        if not hc_m:
            raise RuntimeError(f"HubCloud link not found on {source_url}")
        return resolve_hubcloud_to_fsl(hc_m.group(1).replace("&amp;", "&"))
    return source_url


def probe_metadata(fsl_url: str) -> tuple[str, int]:
    parsed = urllib.parse.urlparse(fsl_url)
    qs = urllib.parse.parse_qs(parsed.query)
    rcd = qs.get("response-content-disposition", [""])[0]
    m = re.search(r'filename="?([^";]+)"?', rcd, re.I)
    filename = os.path.basename(urllib.parse.unquote(m.group(1))).strip() if m else ""
    total_size = 0

    try:
        req = urllib.request.Request(
            fsl_url,
            headers={"User-Agent": UA, "Range": "bytes=0-0"},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            if not filename:
                cd = resp.headers.get("Content-Disposition", "")
                m2 = re.search(r'filename="?([^";]+)"?', cd, re.I)
                if m2:
                    filename = os.path.basename(urllib.parse.unquote(m2.group(1))).strip()
            cr = resp.headers.get("Content-Range", "")
            if "/" in cr:
                tail = cr.rsplit("/", 1)[-1].strip()
                if tail.isdigit():
                    total_size = int(tail)
            if total_size <= 0:
                cl = resp.headers.get("Content-Length", "")
                if cl.isdigit():
                    total_size = int(cl)
    except Exception:
        pass

    if not filename:
        base = os.path.basename(urllib.parse.unquote(parsed.path))
        filename = base or "mirrored_movie.mkv"
    return filename, total_size


def main() -> int:
    source_url = os.environ.get("SOURCE_URL", "").strip()
    if not source_url:
        print("ERROR: SOURCE_URL is empty", file=sys.stderr)
        return 1

    custom_name = os.environ.get("CUSTOM_FILENAME", "").strip()
    account_id = os.environ.get("FF_ACCOUNT_ID", "").strip()
    parent_id = os.environ.get("FF_PARENT_ID", "").strip()

    print(f"Resolving FSL link from: {source_url}")
    fsl_url = resolve_source_to_fsl(source_url)
    detected_name, total_size = probe_metadata(fsl_url)
    filename = custom_name or detected_name
    safe_name = urllib.parse.quote(filename)

    if account_id and parent_id:
        upload_url = f"https://w.fuckingfast.net/{urllib.parse.quote(parent_id)}/{safe_name}"
    else:
        upload_url = f"https://w.fuckingfast.net/{safe_name}"

    print(f"Filename: {filename}")
    print(f"Detected size: {total_size} bytes")
    print(f"Uploading stream -> {upload_url}")

    if total_size > 0:
        dl_cmd = ["curl", "-fsSL", "--retry", "3", "-A", UA, fsl_url]
        up_cmd = [
            "curl", "-sS", "-w", "\nHTTP_CODE:%{http_code}",
            "-T", "-",
            "-H", f"Content-Length: {total_size}",
            "-H", "Transfer-Encoding:",
            upload_url,
        ]
        if account_id:
            up_cmd[1:1] = ["-H", f"Authorization: Bearer {account_id}"]

        dl_proc = subprocess.Popen(dl_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        up_proc = subprocess.Popen(up_cmd, stdin=dl_proc.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if dl_proc.stdout:
            dl_proc.stdout.close()

        out, err = up_proc.communicate()
        dl_err = dl_proc.stderr.read().decode("utf-8", "ignore") if dl_proc.stderr else ""
        dl_rc = dl_proc.wait()

        if dl_rc != 0 or up_proc.returncode != 0:
            print(f"Download rc={dl_rc}, Upload rc={up_proc.returncode}", file=sys.stderr)
            if dl_err:
                print("Download stderr:", dl_err, file=sys.stderr)
            if err:
                print("Upload stderr:", err.decode("utf-8", "ignore"), file=sys.stderr)
            return 1
        raw_out = out.decode("utf-8", "ignore").strip()
    else:
        tmp_path = f"/tmp/{os.path.basename(filename)}"
        subprocess.run(["curl", "-fsSL", "--retry", "3", "-A", UA, "-o", tmp_path, fsl_url], check=True)
        up_cmd = ["curl", "-sS", "-w", "\nHTTP_CODE:%{http_code}", "-T", tmp_path, upload_url]
        if account_id:
            up_cmd[1:1] = ["-H", f"Authorization: Bearer {account_id}"]
        res = subprocess.run(up_cmd, capture_output=True, text=True, check=True)
        raw_out = res.stdout.strip()
        try:
            os.remove(tmp_path)
        except OSError:
            pass

    http_code = ""
    resp_text = raw_out
    if "HTTP_CODE:" in raw_out:
        resp_text, http_code = raw_out.rsplit("HTTP_CODE:", 1)
        resp_text = resp_text.strip()
        http_code = http_code.strip()

    print(f"Upload HTTP {http_code} response: {resp_text}")
    if http_code and not http_code.startswith("2"):
        return 1
    data = json.loads(resp_text)
    file_id = data.get("data", {}).get("id", "")
    if not file_id:
        print("ERROR: No file id returned from w.fuckingfast.net", file=sys.stderr)
        return 1

    ff_url = f"https://fuckingfast.net/{file_id}"
    expiry = data.get("data", {}).get("expiry", "unknown")
    size = data.get("data", {}).get("size", 0)
    print(f"SUCCESS: {ff_url}")

    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as sf:
            sf.write(
                f"### FuckingFast Mirror Complete\n"
                f"- **File:** `{filename}`\n"
                f"- **Size:** `{size}` bytes\n"
                f"- **URL:** {ff_url}\n"
                f"- **Expiry:** `{expiry}`\n"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
