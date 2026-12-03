#!/usr/bin/env python3
"""
Gihren PC Port Launcher (Tkinter GUI + headless CLI).

Manages disc verification, ps2-native-recomp setup & overlay patching, modular
translation pack installation/compilation (plus optional local PSP patch import),
and launching ps2run cleanly on Linux and Windows.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import io
import json
import os
import platform
import queue
import re
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import urllib.parse
import urllib.request
import zipfile

PORT_ROOT = os.path.dirname(os.path.abspath(__file__))
TOOLS_DIR = os.path.join(PORT_ROOT, "tools")
OVERLAY_SCRIPT = os.path.join(PORT_ROOT, "runtime_overlay", "apply_overlay.py")
PACKS_DIR = os.path.join(PORT_ROOT, "packs")
WORK_DIR = os.path.join(PORT_ROOT, "work")
DISC_FILES_DIR = os.path.join(WORK_DIR, "disc_files")
PSP_IMPORT_DIR = os.path.join(WORK_DIR, "psp_imported")
COMPILED_PACKS_DIR = os.path.join(WORK_DIR, "compiled_packs")
SAVES_DIR = os.path.join(PORT_ROOT, "saves")
CONFIG_PATH = os.path.join(PORT_ROOT, "launcher_config.json")

UPSTREAM_URL = "https://github.com/exoteric33/ps2-native-recomp.git"
UPSTREAM_COMMIT = "998cbc1"
PSP_ONLY_PACK_ID = "__psp_only__"

OFFICIAL_PACK_REPO = "bolidbake/gihren-axis-v-pc-port"
OFFICIAL_PACK_RELEASE_API = f"https://api.github.com/repos/{OFFICIAL_PACK_REPO}/releases/latest"
OFFICIAL_PACK_DOWNLOAD_PREFIX = f"https://github.com/{OFFICIAL_PACK_REPO}/releases/download/"
OFFICIAL_PACK_ASSET_RE = re.compile(r"^gihren-en-pack-v[0-9A-Za-z._-]+\.zip$")
ALLOWED_GITHUB_DOWNLOAD_HOSTS = frozenset(
    {
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
        "codeload.github.com",
    }
)
MAX_API_JSON_BYTES = 1 * 1024 * 1024
MAX_PACK_ZIP_BYTES = 16 * 1024 * 1024
MAX_PACK_UNCOMPRESSED_BYTES = 32 * 1024 * 1024
MAX_PACK_FILE_COUNT = 512
MAX_RECOMP_ARCHIVE_BYTES = 128 * 1024 * 1024
NETWORK_TIMEOUT_SECS = 20
ALLOWED_PACK_FILENAMES = frozenset({"pack.json", "readme.md", "credits.md", "license", "license.txt"})
ALLOWED_PACK_EXTENSIONS = frozenset({".json", ".tsv", ".txt", ".md", ".ttf", ".otf", ".png"})


def compiled_dir_for_pack(pack_id: str) -> str:
    sub = "_psp_only" if pack_id == PSP_ONLY_PACK_ID else pack_id
    return os.path.join(COMPILED_PACKS_DIR, sub)


def normalize_pack_arg(value: str | None) -> str | None:
    if value is None:
        return None
    if value == "none":
        return ""
    if value == "psp-only":
        return PSP_ONLY_PACK_ID
    return value

sys.path.insert(0, TOOLS_DIR)
import psp_patch_import  # noqa: E402
import verify_disc  # noqa: E402


def default_recomp_dir() -> str:
    candidates = [
        os.path.join(PORT_ROOT, "ps2-native-recomp"),
        os.path.abspath(os.path.join(PORT_ROOT, "..", "tools", "ps2-native-recomp")),
    ]
    for c in candidates:
        if os.path.isfile(os.path.join(c, "CMakeLists.txt")):
            return c
    return candidates[0]


def default_config() -> dict:
    return {
        "iso_path": "",
        "recomp_dir": default_recomp_dir(),
        "active_pack": "",
        "psp_patch_path": "",
        "scale": 2,
        "fullscreen": False,
        "widescreen": False,
        "window_title": "Gihren's Greed: Menace of Axis V",
        "memcard_path": os.path.join(SAVES_DIR, "gihren.ps2"),
        "use_system_file_picker": True,
        "use_bundled_font": True,
    }


def _is_foreign_os_path(path: str) -> bool:
    p = path.strip()
    if not p or os.path.exists(p):
        return False
    if platform.system() == "Windows":
        return p.startswith("/") and not p.startswith("//")
    return bool(re.match(r"^[A-Za-z]:[/\\]", p))


def load_config() -> dict:
    cfg = default_config()
    if os.path.isfile(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                cfg.update(loaded)
        except Exception:
            pass
    if not cfg.get("recomp_dir") or _is_foreign_os_path(str(cfg.get("recomp_dir", ""))):
        cfg["recomp_dir"] = default_recomp_dir()
    if not cfg.get("memcard_path") or _is_foreign_os_path(str(cfg.get("memcard_path", ""))):
        cfg["memcard_path"] = os.path.join(SAVES_DIR, "gihren.ps2")
    return cfg


def save_config(cfg: dict) -> None:
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)
        f.write("\n")


def detect_linux_file_picker() -> str | None:
    """Return the preferred native Linux file dialog helper (kdialog/zenity/yad) if installed."""
    if platform.system() != "Linux":
        return None
    desktop = (os.environ.get("XDG_CURRENT_DESKTOP", "") + " " + os.environ.get("DESKTOP_SESSION", "")).lower()
    if any(k in desktop for k in ("kde", "plasma", "lxqt")):
        order = ("kdialog", "zenity", "yad")
    else:
        order = ("zenity", "kdialog", "yad")
    for candidate in order:
        if shutil.which(candidate):
            return candidate
    return None


def build_linux_picker_cmd(
    picker: str,
    mode: str,
    title: str,
    initialdir: str,
    filetypes: list[tuple[str, str]] | None = None,
) -> list[str]:
    """Build command arguments for kdialog, zenity, or yad file/directory selection."""
    start_dir = os.path.abspath(initialdir) if initialdir and os.path.isdir(initialdir) else PORT_ROOT
    start_dir_slash = start_dir.rstrip(os.sep) + os.sep

    if mode == "dir":
        if picker == "kdialog":
            return ["kdialog", "--title", title, "--getexistingdirectory", start_dir]
        if picker == "zenity":
            return ["zenity", "--file-selection", "--directory", f"--title={title}", f"--filename={start_dir_slash}"]
        if picker == "yad":
            return ["yad", "--file", "--directory", f"--title={title}", f"--filename={start_dir_slash}"]
        raise ValueError(f"Unsupported picker: {picker!r}")

    if mode == "file":
        norm_filters: list[tuple[str, str]] = []
        for label, patterns in filetypes or []:
            pats = " ".join("*" if p == "*.*" else p for p in patterns.split())
            if pats:
                norm_filters.append((label, pats))

        if picker == "kdialog":
            cmd = ["kdialog", "--title", title, "--getopenfilename", start_dir]
            if norm_filters:
                cmd.append("\n".join(f"{label} ({pats})" for label, pats in norm_filters))
            return cmd
        if picker == "zenity":
            cmd = ["zenity", "--file-selection", f"--title={title}", f"--filename={start_dir_slash}"]
            for label, pats in norm_filters:
                cmd.append(f"--file-filter={label} | {pats}")
            return cmd
        if picker == "yad":
            cmd = ["yad", "--file", f"--title={title}", f"--filename={start_dir_slash}"]
            for label, pats in norm_filters:
                cmd.append(f"--file-filter={label} | {pats}")
            return cmd
        raise ValueError(f"Unsupported picker: {picker!r}")

    raise ValueError(f"Unsupported picker mode: {mode!r}")


def run_linux_picker(
    picker: str,
    mode: str,
    title: str,
    initialdir: str,
    filetypes: list[tuple[str, str]] | None = None,
) -> str | None:
    """Invoke a native Linux picker. Returns path on OK, '' on cancel, or None if picker failed."""
    try:
        cmd = build_linux_picker_cmd(picker, mode, title, initialdir, filetypes=filetypes)
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    except OSError:
        return None
    if res.returncode == 0:
        return res.stdout.strip()
    if res.returncode == 1:
        return ""
    return None


def find_ps2run(recomp_dir: str) -> str | None:
    exe = "ps2run.exe" if platform.system() == "Windows" else "ps2run"
    cand = os.path.join(os.path.abspath(recomp_dir), "build", "native-ghiren", exe)
    return cand if os.path.isfile(cand) else None


def list_installed_packs() -> list[dict]:
    packs: list[dict] = []
    if not os.path.isdir(PACKS_DIR):
        return packs
    for name in sorted(os.listdir(PACKS_DIR)):
        pdir = os.path.join(PACKS_DIR, name)
        mpath = os.path.join(pdir, "pack.json")
        if os.path.isdir(pdir) and os.path.isfile(mpath):
            try:
                with open(mpath, "r", encoding="utf-8") as f:
                    manifest = json.load(f)
                compiled_dir = os.path.join(COMPILED_PACKS_DIR, name)
                cmanifest_path = os.path.join(compiled_dir, "compile_manifest.json")
                cinfo = None
                if os.path.isfile(cmanifest_path):
                    with open(cmanifest_path, "r", encoding="utf-8") as cf:
                        cinfo = json.load(cf)
                packs.append(
                    {
                        "dir_name": name,
                        "id": manifest.get("id", name),
                        "name": manifest.get("name", name),
                        "version": manifest.get("version", ""),
                        "pack_dir": pdir,
                        "compiled_dir": compiled_dir if cinfo else None,
                        "compile_info": cinfo,
                    }
                )
            except Exception:
                continue
    return packs


def _validate_https_url(url: str, allowed_hosts: frozenset[str], required_prefix: str | None = None) -> str:
    if not isinstance(url, str) or not url:
        raise RuntimeError("Empty URL refused")
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url):
        raise RuntimeError(f"Invalid control/whitespace characters in URL: {url!r}")
    parsed = urllib.parse.urlsplit(url)
    try:
        port = parsed.port
    except ValueError as exc:
        raise RuntimeError(f"Invalid URL port in {url!r}: {exc}") from exc
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https":
        raise RuntimeError(f"Non-HTTPS URL refused: {url!r}")
    if parsed.username is not None or parsed.password is not None:
        raise RuntimeError(f"Credentials in URL refused: {url!r}")
    if port not in (None, 443):
        raise RuntimeError(f"Non-standard HTTPS port refused: {url!r}")
    if not host or host not in allowed_hosts:
        raise RuntimeError(f"URL host not in allowlist ({host!r}): {url!r}")
    if required_prefix is not None and not url.startswith(required_prefix):
        raise RuntimeError(f"URL does not match required prefix {required_prefix!r}: {url!r}")
    return url


class _StrictHTTPSRedirectHandler(urllib.request.HTTPRedirectHandler):
    max_redirections = 5
    max_repeats = 2

    def __init__(self, allowed_redirect_hosts: frozenset[str]) -> None:
        super().__init__()
        self.allowed_redirect_hosts = allowed_redirect_hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        resolved = urllib.parse.urljoin(req.full_url, newurl)
        _validate_https_url(resolved, self.allowed_redirect_hosts)
        if sum(getattr(req, "redirect_dict", {}).values()) >= self.max_redirections:
            raise urllib.error.HTTPError(resolved, code, "Too many HTTPS redirects", headers, fp)
        new_req = super().redirect_request(req, fp, code, msg, headers, resolved)
        if new_req is None:
            return None
        old_host = (urllib.parse.urlsplit(req.full_url).hostname or "").lower()
        new_host = (urllib.parse.urlsplit(resolved).hostname or "").lower()
        if old_host != new_host:
            for hdr_map in (new_req.headers, new_req.unredirected_hdrs):
                for key in list(hdr_map.keys()):
                    if key.lower() in ("authorization", "cookie"):
                        del hdr_map[key]
        return new_req


def _build_safe_https_opener(allowed_redirect_hosts: frozenset[str]) -> urllib.request.OpenerDirector:
    opener = urllib.request.OpenerDirector()
    opener.add_handler(urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    opener.add_handler(_StrictHTTPSRedirectHandler(allowed_redirect_hosts))
    opener.add_handler(urllib.request.HTTPErrorProcessor())
    opener.add_handler(urllib.request.HTTPDefaultErrorHandler())
    return opener


def _https_stream_to_writer(
    url: str,
    writer,
    allowed_initial_hosts: frozenset[str],
    allowed_redirect_hosts: frozenset[str],
    max_bytes: int,
    required_prefix: str | None = None,
    accept: str = "application/octet-stream",
) -> tuple[int, str]:
    _validate_https_url(url, allowed_initial_hosts, required_prefix=required_prefix)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "gihren-pc-port-launcher",
            "Accept": accept,
        },
    )
    opener = _build_safe_https_opener(allowed_redirect_hosts)
    with opener.open(req, timeout=NETWORK_TIMEOUT_SECS) as resp:
        _validate_https_url(resp.geturl(), allowed_initial_hosts | allowed_redirect_hosts)
        cl_raw = resp.headers.get("Content-Length") if resp.headers else None
        if cl_raw is not None:
            try:
                cl = int(cl_raw)
            except ValueError as exc:
                raise RuntimeError(f"Invalid Content-Length header: {cl_raw!r}") from exc
            if cl < 0 or cl > max_bytes:
                raise RuntimeError(f"Download size {cl} exceeds limit ({max_bytes} bytes)")
        hasher = hashlib.sha256()
        total = 0
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise RuntimeError(f"Download exceeds size limit ({max_bytes} bytes)")
            hasher.update(chunk)
            writer.write(chunk)
    return total, hasher.hexdigest()


def _https_download_bytes(
    url: str,
    allowed_initial_hosts: frozenset[str],
    allowed_redirect_hosts: frozenset[str],
    max_bytes: int,
    required_prefix: str | None = None,
    accept: str = "application/octet-stream",
) -> bytes:
    buf = io.BytesIO()
    _https_stream_to_writer(
        url,
        buf,
        allowed_initial_hosts=allowed_initial_hosts,
        allowed_redirect_hosts=allowed_redirect_hosts,
        max_bytes=max_bytes,
        required_prefix=required_prefix,
        accept=accept,
    )
    return buf.getvalue()


def _https_download_to_file(
    url: str,
    dst_path: str,
    allowed_initial_hosts: frozenset[str],
    allowed_redirect_hosts: frozenset[str],
    max_bytes: int,
    required_prefix: str | None = None,
    log=None,
) -> tuple[int, str]:
    if log:
        log(f"[net] GET {url}")
    with open(dst_path, "wb") as fout:
        return _https_stream_to_writer(
            url,
            fout,
            allowed_initial_hosts=allowed_initial_hosts,
            allowed_redirect_hosts=allowed_redirect_hosts,
            max_bytes=max_bytes,
            required_prefix=required_prefix,
            accept="application/octet-stream",
        )


def _safe_zip_target(dst_root: str, member_name: str) -> str:
    if "\x00" in member_name or "\\" in member_name:
        raise RuntimeError(f"Unsafe zip member path refused: {member_name!r}")
    if member_name.startswith("/") or ".." in member_name.split("/"):
        raise RuntimeError(f"Path traversal refused: {member_name!r}")
    rel = os.path.normpath(member_name)
    if os.path.isabs(rel) or rel.startswith("..") or ":" in rel.split(os.sep)[0]:
        raise RuntimeError(f"Unsafe zip member path refused: {member_name!r}")
    out = os.path.abspath(os.path.join(dst_root, rel))
    base = os.path.abspath(dst_root)
    if os.path.commonpath([base, out]) != base:
        raise RuntimeError(f"Path traversal refused: {member_name!r}")
    return out


def _check_zip_member_regular(info: zipfile.ZipInfo) -> None:
    mode = (info.external_attr >> 16) & 0o170000
    if mode != 0 and not stat.S_ISREG(mode):
        raise RuntimeError(f"Non-regular archive member refused (mode={oct(mode)}): {info.filename!r}")


def _check_pack_filename_allowed(rel: str) -> None:
    norm_rel = rel.replace("\\", "/")
    base = os.path.basename(norm_rel).lower()
    ext = os.path.splitext(base)[1].lower()
    if base not in ALLOWED_PACK_FILENAMES and ext not in ALLOWED_PACK_EXTENSIONS:
        raise RuntimeError(f"Disallowed file type in translation pack: {rel!r}")


def _read_zip_member_bounded(zf: zipfile.ZipFile, member_name: str, max_bytes: int) -> bytes:
    info = zf.getinfo(member_name)
    _check_zip_member_regular(info)
    chunks: list[bytes] = []
    total = 0
    with zf.open(info, "r") as zsrc:
        while True:
            chunk = zsrc.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise RuntimeError(f"Archive entry {member_name!r} exceeds limit ({max_bytes} bytes)")
            chunks.append(chunk)
    return b"".join(chunks)


def install_pack(source_path: str) -> dict:
    src = os.path.abspath(source_path)
    if not os.path.exists(src):
        raise FileNotFoundError(f"Pack source does not exist: {src}")
    os.makedirs(PACKS_DIR, exist_ok=True)

    if os.path.isdir(src):
        mpath = os.path.join(src, "pack.json")
        if not os.path.isfile(mpath):
            raise RuntimeError(f"Directory does not contain pack.json: {src}")
        with open(mpath, "r", encoding="utf-8") as f:
            manifest = json.load(f)
        pack_id = str(manifest.get("id", "")).strip()
        if not re.match(r"^[A-Za-z0-9._-]+$", pack_id) or pack_id in (".", "..", PSP_ONLY_PACK_ID):
            raise RuntimeError(f"Invalid pack id in pack.json: {pack_id!r}")
        dst = os.path.join(PACKS_DIR, pack_id)
        if os.path.exists(dst):
            shutil.rmtree(dst)
        shutil.copytree(src, dst)
        return manifest

    if zipfile.is_zipfile(src):
        with zipfile.ZipFile(src, "r") as zf:
            names = [i.filename for i in zf.infolist() if not i.is_dir()]
            pack_jsons = [n for n in names if os.path.basename(n) == "pack.json"]
            if not pack_jsons:
                raise RuntimeError(f"Archive contains no pack.json: {src}")
            pack_json_member = min(pack_jsons, key=len)
            prefix = os.path.dirname(pack_json_member)
            if prefix and not prefix.endswith("/"):
                prefix += "/"
            manifest = json.loads(_read_zip_member_bounded(zf, pack_json_member, MAX_API_JSON_BYTES).decode("utf-8"))
            pack_id = str(manifest.get("id", "")).strip()
            if not re.match(r"^[A-Za-z0-9._-]+$", pack_id) or pack_id in (".", "..", PSP_ONLY_PACK_ID):
                raise RuntimeError(f"Invalid pack id in pack.json: {pack_id!r}")
            dst = os.path.join(PACKS_DIR, pack_id)
            staging = tempfile.mkdtemp(prefix=f".staging_{pack_id}_", dir=PACKS_DIR)
            try:
                file_count = 0
                total_uncompressed = 0
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    _check_zip_member_regular(info)
                    fname = info.filename
                    if prefix:
                        if not fname.startswith(prefix):
                            continue
                        rel = fname[len(prefix) :]
                    else:
                        rel = fname
                    if not rel:
                        continue
                    file_count += 1
                    if file_count > MAX_PACK_FILE_COUNT:
                        raise RuntimeError(f"Pack archive exceeds maximum file count ({MAX_PACK_FILE_COUNT})")
                    _check_pack_filename_allowed(rel)
                    target = _safe_zip_target(staging, rel)
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    with zf.open(info, "r") as zsrc, open(target, "wb") as fout:
                        while True:
                            chunk = zsrc.read(65536)
                            if not chunk:
                                break
                            total_uncompressed += len(chunk)
                            if total_uncompressed > MAX_PACK_UNCOMPRESSED_BYTES:
                                raise RuntimeError(
                                    f"Pack archive exceeds uncompressed size limit ({MAX_PACK_UNCOMPRESSED_BYTES} bytes)"
                                )
                            fout.write(chunk)
                backup = None
                if os.path.exists(dst):
                    backup = tempfile.mkdtemp(prefix=f".backup_{pack_id}_", dir=PACKS_DIR)
                    os.rmdir(backup)
                    os.replace(dst, backup)
                try:
                    os.replace(staging, dst)
                except Exception:
                    if backup and os.path.exists(backup) and not os.path.exists(dst):
                        os.replace(backup, dst)
                    raise
                if backup and os.path.exists(backup):
                    shutil.rmtree(backup, ignore_errors=True)
                return manifest
            finally:
                if os.path.exists(staging):
                    shutil.rmtree(staging, ignore_errors=True)

    raise RuntimeError(f"Unsupported pack source (expected folder or .zip): {src}")


def download_official_en_pack(log=print) -> dict:
    """Fetch and verify the latest official EN translation pack from GitHub Releases."""
    log(f"[pack-dl] Checking latest official release ({OFFICIAL_PACK_REPO})...")
    api_raw = _https_download_bytes(
        OFFICIAL_PACK_RELEASE_API,
        allowed_initial_hosts=frozenset({"api.github.com"}),
        allowed_redirect_hosts=frozenset({"api.github.com"}),
        max_bytes=MAX_API_JSON_BYTES,
        required_prefix=OFFICIAL_PACK_RELEASE_API,
        accept="application/vnd.github+json",
    )
    release = json.loads(api_raw.decode("utf-8"))
    if not isinstance(release, dict):
        raise RuntimeError("Invalid release metadata JSON from GitHub API")
    tag_name = str(release.get("tag_name", "")).strip() or "unknown"
    assets = release.get("assets")
    if not isinstance(assets, list):
        raise RuntimeError("GitHub release metadata missing assets list")

    chosen = None
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name", ""))
        if OFFICIAL_PACK_ASSET_RE.match(name):
            chosen = asset
            break
    if chosen is None:
        raise RuntimeError(f"No matching official English pack asset found in release {tag_name}")

    asset_name = str(chosen.get("name", ""))
    dl_url = str(chosen.get("browser_download_url", ""))
    _validate_https_url(dl_url, frozenset({"github.com"}), required_prefix=OFFICIAL_PACK_DOWNLOAD_PREFIX)

    os.makedirs(WORK_DIR, exist_ok=True)
    with tempfile.NamedTemporaryFile(prefix="dl_en_pack_", suffix=".zip", dir=WORK_DIR, delete=False) as tf:
        tmp_zip = tf.name
    try:
        size_bytes, actual_sha256 = _https_download_to_file(
            dl_url,
            tmp_zip,
            allowed_initial_hosts=frozenset({"github.com"}),
            allowed_redirect_hosts=ALLOWED_GITHUB_DOWNLOAD_HOSTS,
            max_bytes=MAX_PACK_ZIP_BYTES,
            required_prefix=OFFICIAL_PACK_DOWNLOAD_PREFIX,
            log=log,
        )
        digest = chosen.get("digest")
        if isinstance(digest, str) and digest.startswith("sha256:"):
            expected_hex = digest.split(":", 1)[1].strip().lower()
            if not re.fullmatch(r"[0-9a-f]{64}", expected_hex):
                raise RuntimeError(f"Malformed SHA-256 digest in release metadata: {digest!r}")
            if not hmac.compare_digest(actual_sha256, expected_hex):
                raise RuntimeError(
                    f"Downloaded pack SHA-256 mismatch: expected {expected_hex}, got {actual_sha256}"
                )
        manifest = install_pack(tmp_zip)
        log(
            f"[pack-dl] release={tag_name} asset={asset_name} size={size_bytes} "
            f"sha256={actual_sha256} -> installed id={manifest['id']} v={manifest.get('version', '')}"
        )
        return manifest
    finally:
        if os.path.exists(tmp_zip):
            os.remove(tmp_zip)


def run_logged(cmd: list[str], cwd: str | None = None, env: dict | None = None, log=print) -> int:
    log(f"$ {' '.join(cmd)}")
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    assert proc.stdout is not None
    for line in proc.stdout:
        log(line.rstrip("\r\n"))
    return proc.wait()


def _download_recomp_archive(recomp_dir: str, url: str, commit: str, log=print) -> None:
    repo_base = url[:-4] if url.endswith(".git") else url
    archive_url = f"{repo_base}/archive/{commit}.zip"
    log(f"[setup] git not found; downloading {archive_url}...")
    os.makedirs(recomp_dir, exist_ok=True)
    with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tf:
        tmp_zip = tf.name
    try:
        _https_download_to_file(
            archive_url,
            tmp_zip,
            allowed_initial_hosts=frozenset({"github.com"}),
            allowed_redirect_hosts=ALLOWED_GITHUB_DOWNLOAD_HOSTS,
            max_bytes=MAX_RECOMP_ARCHIVE_BYTES,
            required_prefix="https://github.com/",
            log=log,
        )
        with zipfile.ZipFile(tmp_zip, "r") as zf:
            members = [i for i in zf.infolist() if not i.is_dir()]
            if not members:
                raise RuntimeError(f"Empty upstream archive: {archive_url}")
            first_parts = members[0].filename.split("/", 1)
            prefix = (first_parts[0] + "/") if len(first_parts) == 2 else ""
            for info in members:
                _check_zip_member_regular(info)
                rel = info.filename[len(prefix) :] if (prefix and info.filename.startswith(prefix)) else info.filename
                if not rel:
                    continue
                target = _safe_zip_target(recomp_dir, rel)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with zf.open(info, "r") as zsrc, open(target, "wb") as fout:
                    shutil.copyfileobj(zsrc, fout)
    except Exception:
        if os.path.isdir(recomp_dir) and not os.path.isfile(os.path.join(recomp_dir, "CMakeLists.txt")):
            shutil.rmtree(recomp_dir, ignore_errors=True)
        raise
    finally:
        if os.path.exists(tmp_zip):
            os.remove(tmp_zip)


def setup_recomp(recomp_dir: str, url: str = UPSTREAM_URL, commit: str = UPSTREAM_COMMIT, log=print) -> None:
    recomp_dir = os.path.abspath(recomp_dir)
    if not os.path.isfile(os.path.join(recomp_dir, "CMakeLists.txt")):
        if os.path.exists(recomp_dir) and os.listdir(recomp_dir):
            raise RuntimeError(f"Target directory exists and is not empty: {recomp_dir}")
        os.makedirs(os.path.dirname(recomp_dir), exist_ok=True)
        if shutil.which("git"):
            rc = run_logged(["git", "clone", url, recomp_dir], log=log)
            if rc != 0:
                raise RuntimeError(f"git clone failed with exit code {rc}")
            rc = run_logged(["git", "-C", recomp_dir, "checkout", commit], log=log)
            if rc != 0:
                raise RuntimeError(f"git checkout {commit} failed with exit code {rc}")
        else:
            _download_recomp_archive(recomp_dir, url, commit, log=log)
    rc = run_logged([sys.executable, OVERLAY_SCRIPT, "patch-runtime", recomp_dir], log=log)
    if rc != 0:
        raise RuntimeError(f"apply_overlay patch-runtime failed with exit code {rc}")


def ensure_disc_extracted(iso_path: str, recomp_dir: str | None = None, log=print) -> str:
    if not iso_path or not os.path.isfile(iso_path):
        raise FileNotFoundError(f"Disc image not found: {iso_path!r}")
    resolved = verify_disc.resolve_iso_path(iso_path, recomp_dir)
    res = verify_disc.extract_disc_files(resolved, DISC_FILES_DIR)
    log(
        f"[disc] ready in {res['out_dir']} "
        f"(extracted={len(res['extracted'])}, cached={len(res['skipped_existing'])}, VER={res['ver']})"
    )
    return DISC_FILES_DIR


def compile_pack_pipeline(
    pack_id: str,
    iso_path: str,
    psp_patch_path: str | None = None,
    recomp_dir: str | None = None,
    use_bundled_font: bool = True,
    log=print,
) -> dict:
    import pack_compiler

    if pack_id == PSP_ONLY_PACK_ID:
        if not psp_patch_path or not os.path.exists(psp_patch_path):
            raise FileNotFoundError("PSP Patch Only mode requires selecting a PSP English Patch folder or .zip first.")
        disc_dir = ensure_disc_extracted(iso_path, recomp_dir=recomp_dir, log=log)
        log(f"[psp-patch] importing standalone tables from {psp_patch_path}...")
        meta = psp_patch_import.import_psp_patch(disc_dir, psp_patch_path, PSP_IMPORT_DIR)
        log(
            f"[psp-patch] units={meta['units']}, weapons={meta['weapons']}, "
            f"pilots={meta['pilots_changed']}/{meta['pilots_total']}, "
            f"locations={meta['locations_changed']}/{meta['locations_total']}"
        )
        out_dir = compiled_dir_for_pack(PSP_ONLY_PACK_ID)
        summary = pack_compiler.compile_psp_only(PSP_IMPORT_DIR, out_dir)
        log(
            f"[pack] compiled PSP Patch Only: boot={summary['boot_strings']}, "
            f"scenario={summary['scenario_strings']}, sprites=0, overflows=0"
        )
        return summary

    pack_dir = os.path.join(PACKS_DIR, pack_id)
    if not os.path.isfile(os.path.join(pack_dir, "pack.json")):
        raise FileNotFoundError(f"Installed pack not found: {pack_dir}")

    disc_dir = ensure_disc_extracted(iso_path, recomp_dir=recomp_dir, log=log)
    psp_out = None
    if psp_patch_path and os.path.exists(psp_patch_path):
        log(f"[psp-patch] importing optional tables from {psp_patch_path}...")
        meta = psp_patch_import.import_psp_patch(disc_dir, psp_patch_path, PSP_IMPORT_DIR)
        psp_out = PSP_IMPORT_DIR
        log(
            f"[psp-patch] units={meta['units']}, weapons={meta['weapons']}, "
            f"pilots={meta['pilots_changed']}/{meta['pilots_total']}, "
            f"locations={meta['locations_changed']}/{meta['locations_total']}, "
            f"roboto={'yes' if meta['has_roboto_condensed'] else 'no'}"
        )

    out_dir = compiled_dir_for_pack(pack_id)
    summary = pack_compiler.compile_pack(
        pack_dir=pack_dir,
        disc_dir=disc_dir,
        out_dir=out_dir,
        psp_import_dir=psp_out,
        use_bundled_font=use_bundled_font,
    )
    log(
        f"[pack] compiled {pack_id}: boot={summary['boot_strings']}, "
        f"scenario={summary['scenario_strings']}, sprites={summary['unique_tx_patches']}, "
        f"overflows={summary['overflows']}"
    )
    return summary


def windows_portable_path_dirs(recomp_dir: str) -> list[str]:
    root = os.path.join(os.path.abspath(recomp_dir), "tools", "portable")
    return [
        os.path.join(root, "llvm-mingw", "bin"),
        os.path.join(root, "cmake", "bin"),
        os.path.join(root, "ninja"),
        os.path.join(root, "python"),
        os.path.join(root, "mingit", "cmd"),
        os.path.join(root, "mingit", "usr", "bin"),
        os.path.join(root, "busybox"),
    ]


def _prepend_env_paths(env: dict[str, str], dirs: list[str]) -> str:
    existing_dirs = [d for d in dirs if os.path.isdir(d)]
    cur = env.get("PATH", "")
    merged = os.pathsep.join(existing_dirs + ([cur] if cur else []))
    env["PATH"] = merged
    return merged


def ensure_windows_toolchain(recomp_dir: str, log=print) -> dict[str, str]:
    """Ensure Windows build tools (llvm-mingw, cmake, ninja, bash) are on PATH, fetching portable.ps1 if needed."""
    env = os.environ.copy()
    if platform.system() != "Windows":
        return env

    recomp_dir = os.path.abspath(recomp_dir)
    portable_dirs = windows_portable_path_dirs(recomp_dir)
    merged_path = _prepend_env_paths(env, portable_dirs)

    required = ("clang++", "cmake", "ninja", "bash")
    missing = [tool for tool in required if not shutil.which(tool, path=merged_path)]
    if not missing:
        return env

    portable_ps1 = os.path.join(recomp_dir, "scripts", "portable.ps1")
    if os.path.isfile(portable_ps1):
        ps_bin = shutil.which("powershell.exe") or shutil.which("powershell") or "powershell.exe"
        log(f"[toolchain] Missing {', '.join(missing)}; fetching portable Windows toolchain (llvm-mingw, cmake, ninja, mingit)...")
        rc = run_logged(
            [ps_bin, "-NoLogo", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", portable_ps1],
            cwd=recomp_dir,
            env=env,
            log=log,
        )
        if rc != 0:
            raise RuntimeError(f"portable.ps1 failed with exit code {rc}")
        _prepend_env_paths(env, portable_dirs)

    return env


def find_bash(env_path: str | None = None) -> str:
    if platform.system() != "Windows":
        return shutil.which("bash", path=env_path) or "bash"
    found = shutil.which("bash", path=env_path)
    if found:
        return found
    for cand in (
        r"C:\Program Files\Git\bin\bash.exe",
        r"C:\Program Files\Git\usr\bin\bash.exe",
    ):
        if os.path.isfile(cand):
            return cand
    raise RuntimeError("Git Bash (bash.exe) not found; required by upstream port.sh on Windows.")


def build_port(cfg: dict, skip_recomp: bool = False, log=print) -> None:
    iso_path = os.path.abspath(cfg.get("iso_path", ""))
    recomp_dir = os.path.abspath(cfg.get("recomp_dir", "") or default_recomp_dir())
    if not os.path.isfile(iso_path):
        raise FileNotFoundError(f"Disc image not set or not found: {iso_path!r}")

    setup_recomp(recomp_dir, log=log)
    build_env = ensure_windows_toolchain(recomp_dir, log=log)

    if not skip_recomp:
        port_sh = os.path.join(recomp_dir, "scripts", "port.sh")
        if not os.path.isfile(port_sh):
            raise FileNotFoundError(f"Missing {port_sh}")
        bash_bin = find_bash(build_env.get("PATH"))
        cmd = [bash_bin, port_sh, "ghiren", iso_path, "--native-only"]
        if cfg.get("widescreen"):
            cmd.append("--widescreen")
        rc = run_logged(cmd, cwd=recomp_dir, env=build_env, log=log)
        if rc != 0:
            raise RuntimeError(f"port.sh failed with exit code {rc}")

    gen_dir = os.path.join(recomp_dir, "generated", "ghiren")
    if os.path.isdir(gen_dir):
        rc = run_logged([sys.executable, OVERLAY_SCRIPT, "patch-generated", gen_dir], env=build_env, log=log)
        if rc != 0:
            raise RuntimeError(f"patch-generated failed with exit code {rc}")

    build_dir = os.path.join(recomp_dir, "build", "native-ghiren")
    if os.path.isfile(os.path.join(build_dir, "build.ninja")):
        ninja_bin = shutil.which("ninja", path=build_env.get("PATH")) or "ninja"
        rc = run_logged([ninja_bin, "-C", build_dir, "ps2run"], env=build_env, log=log)
        if rc != 0:
            raise RuntimeError(f"ninja ps2run link failed with exit code {rc}")

    active_pack = str(cfg.get("active_pack") or "").strip()
    if active_pack:
        compile_pack_pipeline(
            active_pack,
            iso_path=iso_path,
            psp_patch_path=cfg.get("psp_patch_path") or None,
            recomp_dir=recomp_dir,
            use_bundled_font=bool(cfg.get("use_bundled_font", True)),
            log=log,
        )
    else:
        log("[build] active_pack is empty; ready to play vanilla Japanese.")


def play_game(
    cfg: dict,
    pack_override: str | None = None,
    headless: bool = False,
    frames: int | None = None,
    log=print,
) -> int:
    recomp_dir = os.path.abspath(cfg.get("recomp_dir", "") or default_recomp_dir())
    ps2run = find_ps2run(recomp_dir)
    if not ps2run:
        raise FileNotFoundError(f"Compiled ps2run not found under {recomp_dir}/build/native-ghiren. Run Build first.")

    iso_path = os.path.abspath(cfg.get("iso_path", ""))
    game_dir = os.path.join(recomp_dir, "games", "ghiren")
    memcard = os.path.abspath(cfg.get("memcard_path") or os.path.join(SAVES_DIR, "gihren.ps2"))
    os.makedirs(os.path.dirname(memcard), exist_ok=True)

    cmd = [ps2run, "--disc", iso_path, "--game-dir", game_dir, "--memcard", memcard]
    if not headless:
        cmd.append("--window")
        if cfg.get("fullscreen"):
            cmd.append("--fullscreen")
    if cfg.get("widescreen"):
        cmd.append("--widescreen")
    if frames is not None:
        cmd.extend(["--frames", str(frames)])

    env = os.environ.copy()
    env["PS2_WINDOW_TITLE"] = cfg.get("window_title") or "Gihren's Greed: Menace of Axis V"
    env["PS2_SCALE"] = str(int(cfg.get("scale", 2)))

    chosen_pack = cfg.get("active_pack", "") if pack_override is None else normalize_pack_arg(pack_override)
    if chosen_pack:
        compiled = compiled_dir_for_pack(chosen_pack)
        if not os.path.isfile(os.path.join(compiled, "boot_strings.tsv")):
            raise RuntimeError(
                f"Pack {chosen_pack!r} is not compiled yet ({compiled}). Run compile-pack / Build first."
            )
        env["GIHREN_PACK_DIR"] = compiled
        env.pop("GIHREN_NO_TRANSLATION", None)
        label = "PSP Patch Only" if chosen_pack == PSP_ONLY_PACK_ID else chosen_pack
        log(f"[play] launching with pack '{label}' ({compiled})")
    else:
        env.pop("GIHREN_PACK_DIR", None)
        env["GIHREN_NO_TRANSLATION"] = "1"
        log("[play] launching vanilla Japanese (GIHREN_NO_TRANSLATION=1)")

    return run_logged(cmd, cwd=PORT_ROOT, env=env, log=log)


def create_shortcut(out_path: str | None = None) -> str:
    py = sys.executable
    launcher_py = os.path.abspath(__file__)
    if platform.system() == "Windows":
        if out_path is None:
            desktop = os.path.join(os.path.expanduser("~"), "Desktop")
            out_path = os.path.join(desktop, "Gihren PC Port.bat")
        os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
        content = f'@echo off\r\ncd /d "{PORT_ROOT}"\r\n"{py}" "{launcher_py}"\r\n'
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(content)
        return out_path

    if out_path is None:
        apps_dir = os.path.join(os.path.expanduser("~"), ".local", "share", "applications")
        out_path = os.path.join(apps_dir, "gihren-pc-port.desktop")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    desktop_entry = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Gihren's Greed: Menace of Axis V (PC Port)\n"
        "Comment=Native PC launcher for Gihren no Yabou - Axis no Kyoui V\n"
        f"Path={PORT_ROOT}\n"
        f'Exec="{py}" "{launcher_py}"\n'
        "Terminal=false\n"
        "Categories=Game;\n"
    )
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(desktop_entry)
    os.chmod(out_path, 0o755)
    return out_path


def get_status(cfg: dict) -> dict:
    recomp_dir = os.path.abspath(cfg.get("recomp_dir", "") or default_recomp_dir())
    ps2run = find_ps2run(recomp_dir)
    iso = cfg.get("iso_path", "")
    return {
        "port_root": PORT_ROOT,
        "recomp_dir": recomp_dir,
        "recomp_present": os.path.isfile(os.path.join(recomp_dir, "CMakeLists.txt")),
        "ps2run": ps2run,
        "iso_path": iso,
        "iso_exists": bool(iso and os.path.isfile(iso)),
        "active_pack": cfg.get("active_pack", ""),
        "psp_patch_path": cfg.get("psp_patch_path", ""),
        "psp_only_compiled": os.path.isfile(os.path.join(compiled_dir_for_pack(PSP_ONLY_PACK_ID), "boot_strings.tsv")),
        "installed_packs": list_installed_packs(),
        "disc_files_extracted": os.path.isfile(os.path.join(DISC_FILES_DIR, "SLPS_259.14")),
    }


def run_cli(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="launcher.py --cli", description="Gihren PC Port CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Show setup and pack status as JSON")

    p_inst = sub.add_parser("install-pack", help="Install a modular pack (.zip or folder)")
    p_inst.add_argument("source")

    sub.add_parser("download-en-pack", help="Download and install the latest official EN translation pack")

    p_ext = sub.add_parser("extract-disc", help="Verify and extract SLPS_259.14 + MKDs into work/disc_files")
    p_ext.add_argument("--iso", default=None)

    p_cmp = sub.add_parser("compile-pack", help="Compile installed translation pack into work/compiled_packs")
    p_cmp.add_argument("--pack", default=None)
    p_cmp.add_argument("--psp-patch", default=None)
    p_cmp.add_argument("--iso", default=None)
    font_grp = p_cmp.add_mutually_exclusive_group()
    font_grp.add_argument("--use-system-font", action="store_true", help="Use OS font instead of bundled Roboto-Condensed.ttf")
    font_grp.add_argument("--use-bundled-font", action="store_true", help="Use bundled Roboto-Condensed.ttf (default)")

    p_set = sub.add_parser("setup-recomp", help="Download/clone pinned ps2-native-recomp & apply runtime overlay")
    p_set.add_argument("--recomp-dir", default=None)
    p_set.add_argument("--url", default=UPSTREAM_URL)
    p_set.add_argument("--commit", default=UPSTREAM_COMMIT)

    p_bld = sub.add_parser("build", help="Build native executable & compile active translation pack")
    p_bld.add_argument("--iso", default=None)
    p_bld.add_argument("--skip-recomp", action="store_true")

    p_ply = sub.add_parser("play", help="Launch ps2run")
    p_ply.add_argument("--pack", default=None, help="Pack id, 'psp-only', or 'none' for Japanese")
    p_ply.add_argument("--headless", action="store_true")
    p_ply.add_argument("--frames", type=int, default=None)
    p_ply.add_argument("--scale", type=int, default=None)
    p_ply.add_argument("--title", default=None)
    p_ply.add_argument("--fullscreen", action="store_true")
    p_ply.add_argument("--widescreen", action="store_true")

    p_sc = sub.add_parser("shortcut", help="Create desktop shortcut")
    p_sc.add_argument("--out", default=None)

    args = parser.parse_args(argv)
    cfg = load_config()

    if args.cmd == "status":
        print(json.dumps(get_status(cfg), indent=2, ensure_ascii=False))
        return 0

    if args.cmd == "install-pack":
        manifest = install_pack(args.source)
        if not cfg.get("active_pack"):
            cfg["active_pack"] = manifest["id"]
            save_config(cfg)
        print(f"[pack] installed '{manifest.get('name')}' (id={manifest['id']}, v={manifest.get('version', '')})")
        return 0

    if args.cmd == "download-en-pack":
        manifest = download_official_en_pack()
        cfg["active_pack"] = manifest["id"]
        save_config(cfg)
        print(f"[pack] installed '{manifest.get('name')}' (id={manifest['id']}, v={manifest.get('version', '')})")
        return 0

    if args.cmd == "extract-disc":
        iso = args.iso or cfg.get("iso_path")
        if not iso:
            raise SystemExit("Pass --iso or configure iso_path first.")
        cfg["iso_path"] = os.path.abspath(iso)
        save_config(cfg)
        ensure_disc_extracted(cfg["iso_path"], cfg.get("recomp_dir"))
        return 0

    if args.cmd == "compile-pack":
        pack_id = normalize_pack_arg(args.pack) if args.pack is not None else cfg.get("active_pack")
        if args.psp_patch is not None:
            cfg["psp_patch_path"] = os.path.abspath(args.psp_patch) if args.psp_patch else ""
        if not pack_id:
            packs = list_installed_packs()
            if packs:
                pack_id = packs[0]["id"]
            elif cfg.get("psp_patch_path"):
                pack_id = PSP_ONLY_PACK_ID
            else:
                raise SystemExit("No translation pack installed in packs/ and no --psp-patch supplied.")
        iso = args.iso or cfg.get("iso_path")
        if not iso:
            raise SystemExit("Pass --iso or configure iso_path first.")
        cfg["iso_path"] = os.path.abspath(iso)
        cfg["active_pack"] = pack_id
        if args.use_system_font:
            cfg["use_bundled_font"] = False
        elif args.use_bundled_font:
            cfg["use_bundled_font"] = True
        save_config(cfg)
        compile_pack_pipeline(
            pack_id,
            iso_path=cfg["iso_path"],
            psp_patch_path=cfg.get("psp_patch_path") or None,
            recomp_dir=cfg.get("recomp_dir"),
            use_bundled_font=bool(cfg.get("use_bundled_font", True)),
        )
        return 0

    if args.cmd == "setup-recomp":
        target = os.path.abspath(args.recomp_dir) if args.recomp_dir else cfg["recomp_dir"]
        cfg["recomp_dir"] = target
        save_config(cfg)
        setup_recomp(target, url=args.url, commit=args.commit)
        return 0

    if args.cmd == "build":
        if args.iso:
            cfg["iso_path"] = os.path.abspath(args.iso)
            save_config(cfg)
        build_port(cfg, skip_recomp=args.skip_recomp)
        return 0

    if args.cmd == "play":
        if args.scale is not None:
            cfg["scale"] = args.scale
        if args.title is not None:
            cfg["window_title"] = args.title
        if args.fullscreen:
            cfg["fullscreen"] = True
        if args.widescreen:
            cfg["widescreen"] = True
        return play_game(cfg, pack_override=args.pack, headless=args.headless, frames=args.frames)

    if args.cmd == "shortcut":
        path = create_shortcut(args.out)
        print(f"[shortcut] created {path}")
        return 0

    return 1


def launch_gui() -> int:
    import tkinter as tk
    from tkinter import filedialog, messagebox, scrolledtext, ttk

    BG = "#121722"
    CARD = "#1b2333"
    INPUT_BG = "#0f141e"
    FG = "#e8edf5"
    MUTED = "#9aa7bd"
    SEL_BG = "#334155"
    SEL_FG = "#ffffff"
    ACCENT = "#3b82f6"
    GREEN = "#34d399"
    RED = "#f87171"

    root = tk.Tk()
    root.title("Gihren PC Port Launcher")
    root.geometry("820x680")
    root.minsize(740, 580)
    root.configure(bg=BG)
    root.option_add("*TCombobox*Listbox.background", "#141b28")
    root.option_add("*TCombobox*Listbox.foreground", FG)
    root.option_add("*TCombobox*Listbox.selectBackground", SEL_BG)
    root.option_add("*TCombobox*Listbox.selectForeground", SEL_FG)

    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(
        ".",
        background=BG,
        foreground=FG,
        fieldbackground=INPUT_BG,
        bordercolor="#2a354b",
        selectbackground=SEL_BG,
        selectforeground=SEL_FG,
    )
    style.configure("Card.TFrame", background=CARD, relief="flat")
    style.configure("TLabel", background=CARD, foreground=FG, font=("TkDefaultFont", 10))
    style.configure("Header.TLabel", background=BG, foreground=FG, font=("TkDefaultFont", 14, "bold"))
    style.configure("Sub.TLabel", background=BG, foreground=MUTED, font=("TkDefaultFont", 9))
    style.configure("Muted.TLabel", background=CARD, foreground=MUTED, font=("TkDefaultFont", 9))
    style.configure("TButton", padding=(10, 5), background="#28344b", foreground=FG)
    style.map("TButton", background=[("active", "#364666")], foreground=[("active", FG)])
    style.configure("Accent.TButton", padding=(12, 6), background=ACCENT, foreground="#ffffff", font=("TkDefaultFont", 10, "bold"))
    style.map("Accent.TButton", background=[("active", "#2563eb")])
    style.configure("TCheckbutton", background=CARD, foreground=FG)
    style.map(
        "TCheckbutton",
        background=[("active", CARD)],
        foreground=[("active", FG), ("disabled", MUTED)],
        indicatorcolor=[("selected", ACCENT), ("!selected", INPUT_BG)],
    )
    style.configure(
        "TEntry",
        foreground=FG,
        fieldbackground=INPUT_BG,
        insertcolor=FG,
        selectbackground=SEL_BG,
        selectforeground=SEL_FG,
    )
    style.map(
        "TEntry",
        selectbackground=[("focus", SEL_BG), ("!focus", "#263244")],
        selectforeground=[("focus", SEL_FG), ("!focus", FG)],
    )
    style.configure(
        "TCombobox",
        foreground=FG,
        fieldbackground=INPUT_BG,
        background="#28344b",
        arrowcolor=FG,
        selectbackground=SEL_BG,
        selectforeground=SEL_FG,
    )
    style.map(
        "TCombobox",
        fieldbackground=[("readonly", INPUT_BG), ("focus", INPUT_BG)],
        foreground=[("readonly", FG), ("focus", FG)],
        selectbackground=[("readonly", SEL_BG), ("focus", SEL_BG), ("!focus", INPUT_BG)],
        selectforeground=[("readonly", SEL_FG), ("focus", SEL_FG), ("!focus", FG)],
        background=[("active", "#364666")],
    )

    cfg = load_config()
    log_q: queue.Queue[str] = queue.Queue()
    busy = {"flag": False}

    def ui_log(msg: str) -> None:
        log_q.put(msg)

    hdr = ttk.Frame(root)
    hdr.pack(fill="x", padx=16, pady=(14, 6))
    ttk.Label(hdr, text="Kidou Senshi Gundam: Gihren no Yabou — Axis no Kyoui V", style="Header.TLabel").pack(anchor="w")
    ttk.Label(hdr, text="Native PC Build & Modular Translation Launcher (SLPS_259.14 • ps2-native-recomp)", style="Sub.TLabel").pack(anchor="w")

    card = ttk.Frame(root, style="Card.TFrame", padding=14)
    card.pack(fill="x", padx=16, pady=6)
    card.columnconfigure(1, weight=1)

    v_iso = tk.StringVar(value=cfg["iso_path"])
    v_iso_status = tk.StringVar(value="Select your PS2 disc image (.iso / .chd / .bin)")
    v_recomp = tk.StringVar(value=cfg["recomp_dir"])
    v_pack = tk.StringVar()
    v_scale = tk.StringVar(value=f"{cfg['scale']}x")
    v_title = tk.StringVar(value=cfg["window_title"])
    v_full = tk.BooleanVar(value=bool(cfg["fullscreen"]))
    v_wide = tk.BooleanVar(value=bool(cfg["widescreen"]))
    v_sys_picker = tk.BooleanVar(value=bool(cfg.get("use_system_file_picker", True)))
    v_bundled_font = tk.BooleanVar(value=bool(cfg.get("use_bundled_font", True)))
    linux_picker = detect_linux_file_picker()

    def sync_cfg() -> dict:
        cfg["iso_path"] = v_iso.get().strip()
        cfg["recomp_dir"] = v_recomp.get().strip()
        cfg["scale"] = int(v_scale.get().rstrip("x") or "2")
        cfg["window_title"] = v_title.get().strip() or "Gihren's Greed: Menace of Axis V"
        cfg["fullscreen"] = bool(v_full.get())
        cfg["widescreen"] = bool(v_wide.get())
        cfg["use_system_file_picker"] = bool(v_sys_picker.get())
        cfg["use_bundled_font"] = bool(v_bundled_font.get())
        sel = v_pack.get()
        cfg["active_pack"] = pack_label_to_id.get(sel, "")
        save_config(cfg)
        return cfg

    def resolve_initial_dir(current_path: str) -> str:
        cur = current_path.strip()
        if cur:
            if os.path.isdir(cur):
                return cur
            parent = os.path.dirname(cur)
            if parent and os.path.isdir(parent):
                return parent
        return PORT_ROOT

    def pick_file(title: str, filetypes: list[tuple[str, str]], current_path: str = "") -> str:
        init_dir = resolve_initial_dir(current_path)
        if platform.system() == "Linux" and v_sys_picker.get() and linux_picker:
            res = run_linux_picker(linux_picker, "file", title, init_dir, filetypes=filetypes)
            if res is not None:
                return res
            ui_log(f"[picker] {linux_picker} failed; falling back to Tk file dialog")
        return filedialog.askopenfilename(title=title, filetypes=filetypes, initialdir=init_dir)

    def pick_directory(title: str, current_path: str = "") -> str:
        init_dir = resolve_initial_dir(current_path)
        if platform.system() == "Linux" and v_sys_picker.get() and linux_picker:
            res = run_linux_picker(linux_picker, "dir", title, init_dir)
            if res is not None:
                return res
            ui_log(f"[picker] {linux_picker} failed; falling back to Tk directory dialog")
        return filedialog.askdirectory(title=title, initialdir=init_dir)

    def check_iso_badge(*_args) -> None:
        path = v_iso.get().strip()
        if not path or not os.path.isfile(path):
            v_iso_status.set("Disc image not selected / not found")
            lbl_iso_status.configure(foreground=MUTED)
            return
        try:
            resolved = verify_disc.resolve_iso_path(path, v_recomp.get().strip())
            info = verify_disc.inspect_iso(resolved)
            if info["is_valid_game"]:
                v_iso_status.set(f"Verified: {info['serial']} (VER {info['ver']}, {info['vmode']})")
                lbl_iso_status.configure(foreground=GREEN)
            else:
                v_iso_status.set(f"Invalid disc: BOOT2={info['boot2']}")
                lbl_iso_status.configure(foreground=RED)
        except Exception as exc:
            v_iso_status.set(f"Disc note: {exc}")
            lbl_iso_status.configure(foreground=MUTED)

    # Row 0: Disc
    ttk.Label(card, text="PS2 Disc Image:").grid(row=0, column=0, sticky="w", pady=4, padx=(0, 8))
    ttk.Entry(card, textvariable=v_iso).grid(row=0, column=1, sticky="ew", pady=4)

    def browse_iso():
        p = pick_file(
            title="Select PS2 Disc Image",
            filetypes=[("Disc Images", "*.iso *.chd *.bin *.cue *.zip"), ("All Files", "*.*")],
            current_path=v_iso.get(),
        )
        if p:
            v_iso.set(p)
            sync_cfg()
            check_iso_badge()

    ttk.Button(card, text="Browse...", command=browse_iso).grid(row=0, column=2, padx=(6, 0), pady=4)
    lbl_iso_status = ttk.Label(card, textvariable=v_iso_status, style="Muted.TLabel")
    lbl_iso_status.grid(row=1, column=1, columnspan=2, sticky="w", pady=(0, 6))

    # Row 2: Engine
    ttk.Label(card, text="Engine Folder:").grid(row=2, column=0, sticky="w", pady=4, padx=(0, 8))
    ttk.Entry(card, textvariable=v_recomp).grid(row=2, column=1, sticky="ew", pady=4)

    def browse_recomp():
        p = pick_directory(title="Select ps2-native-recomp Folder", current_path=v_recomp.get())
        if p:
            v_recomp.set(p)
            sync_cfg()

    ttk.Button(card, text="Browse...", command=browse_recomp).grid(row=2, column=2, padx=(6, 0), pady=4)
    ttk.Label(
        card,
        text=f"Auto-downloads pinned ps2-native-recomp ({UPSTREAM_COMMIT}) if empty — no manual download or git needed.",
        style="Muted.TLabel",
    ).grid(row=3, column=1, columnspan=2, sticky="w", pady=(0, 6))

    # Row 4: Translation Pack
    ttk.Label(card, text="Translation Pack:").grid(row=4, column=0, sticky="w", pady=4, padx=(0, 8))
    pack_frame = ttk.Frame(card, style="Card.TFrame")
    pack_frame.grid(row=4, column=1, columnspan=2, sticky="ew", pady=4)
    pack_frame.columnconfigure(0, weight=1)
    pack_combo = ttk.Combobox(pack_frame, textvariable=v_pack, state="readonly")
    pack_combo.grid(row=0, column=0, sticky="ew")
    pack_label_to_id: dict[str, str] = {}

    def refresh_packs():
        pack_label_to_id.clear()
        labels = ["None (Vanilla Japanese)"]
        pack_label_to_id[labels[0]] = ""
        active_label = labels[0]

        for p in list_installed_packs():
            tag = "compiled" if p["compiled_dir"] else "not built"
            lbl = f"{p['name']} [{p['id']}] ({tag})"
            labels.append(lbl)
            pack_label_to_id[lbl] = p["id"]
            if p["id"] == cfg.get("active_pack"):
                active_label = lbl
        pack_combo["values"] = labels
        v_pack.set(active_label)

    def browse_install_pack():
        p = pick_file(
            title="Select Modular Translation Pack (.zip)",
            filetypes=[("Zip Archives", "*.zip"), ("All Files", "*.*")],
            current_path=PORT_ROOT,
        )
        if not p:
            return
        try:
            manifest = install_pack(p)
            cfg["active_pack"] = manifest["id"]
            save_config(cfg)
            refresh_packs()
            ui_log(f"[pack] installed {manifest.get('name')} ({manifest['id']})")
        except Exception as exc:
            messagebox.showerror("Install Pack Failed", str(exc))

    def do_download_en_pack():
        manifest = download_official_en_pack(log=ui_log)
        cfg["active_pack"] = manifest["id"]
        save_config(cfg)

    ttk.Button(pack_frame, text="Install Pack (.zip)...", command=browse_install_pack).grid(row=0, column=1, padx=(6, 0))
    ttk.Button(
        pack_frame,
        text="Download EN Pack",
        command=lambda: run_bg("Download Official EN Pack", do_download_en_pack),
    ).grid(row=0, column=2, padx=(6, 0))

    # Row 5: Display options
    ttk.Label(card, text="Display & Title:").grid(row=5, column=0, sticky="w", pady=4, padx=(0, 8))
    opt_frame = ttk.Frame(card, style="Card.TFrame")
    opt_frame.grid(row=5, column=1, columnspan=2, sticky="ew", pady=4)
    ttk.Label(opt_frame, text="Scale:").pack(side="left")
    ttk.Combobox(opt_frame, textvariable=v_scale, values=["1x", "2x", "3x"], width=4, state="readonly").pack(side="left", padx=(4, 12))
    ttk.Checkbutton(opt_frame, text="Fullscreen", variable=v_full).pack(side="left", padx=(0, 10))
    ttk.Checkbutton(opt_frame, text="Widescreen (16:9)", variable=v_wide).pack(side="left", padx=(0, 12))
    ttk.Entry(opt_frame, textvariable=v_title).pack(side="left", fill="x", expand=True)

    # Row 6: Font & Linux system file picker toggles
    toggles_frame = ttk.Frame(card, style="Card.TFrame")
    toggles_frame.grid(row=6, column=1, columnspan=2, sticky="w", pady=(2, 0))
    ttk.Checkbutton(
        toggles_frame,
        text="Use Bundled Font (Roboto Condensed)",
        variable=v_bundled_font,
        command=sync_cfg,
    ).pack(side="left", padx=(0, 14))
    if platform.system() == "Linux":
        picker_label = (
            f"Use System File Picker ({linux_picker})"
            if linux_picker
            else "Use System File Picker (install kdialog or zenity)"
        )
        chk_picker = ttk.Checkbutton(
            toggles_frame,
            text=picker_label,
            variable=v_sys_picker,
            command=sync_cfg,
            state="normal" if linux_picker else "disabled",
        )
        chk_picker.pack(side="left")

    # Worker runner
    def run_bg(label: str, fn):
        if busy["flag"]:
            messagebox.showinfo("Busy", "A task is already running.")
            return
        busy["flag"] = True
        sync_cfg()

        def worker():
            ui_log(f"=== {label} ===")
            try:
                fn()
                ui_log(f"=== {label}: DONE ===")
            except Exception as exc:
                ui_log(f"[ERROR] {exc}")
            finally:
                busy["flag"] = False
                root.after(0, refresh_packs)

        threading.Thread(target=worker, daemon=True).start()

    # Action bar
    act = ttk.Frame(root)
    act.pack(fill="x", padx=16, pady=6)

    ttk.Button(
        act,
        text="Download Engine",
        command=lambda: run_bg("Download & Patch Engine", lambda: setup_recomp(cfg["recomp_dir"], log=ui_log)),
    ).pack(side="left", padx=(0, 6))

    ttk.Button(
        act,
        text="Compile Pack",
        command=lambda: run_bg(
            "Compile Translation Pack",
            lambda: compile_pack_pipeline(
                cfg["active_pack"],
                cfg["iso_path"],
                cfg["psp_patch_path"] or None,
                cfg["recomp_dir"],
                use_bundled_font=bool(cfg.get("use_bundled_font", True)),
                log=ui_log,
            )
            if cfg.get("active_pack")
            else ui_log("[pack] No pack selected (Vanilla Japanese active)."),
        ),
    ).pack(side="left", padx=(0, 6))

    ttk.Button(
        act,
        text="Build Port",
        style="Accent.TButton",
        command=lambda: run_bg("Build PC Port", lambda: build_port(cfg, skip_recomp=False, log=ui_log)),
    ).pack(side="left", padx=(0, 6))

    ttk.Button(
        act,
        text="Desktop Shortcut",
        command=lambda: ui_log(f"[shortcut] created {create_shortcut()}"),
    ).pack(side="left", padx=(0, 6))

    ttk.Button(
        act,
        text="Play",
        style="Accent.TButton",
        command=lambda: run_bg("Launch Game", lambda: play_game(cfg, log=ui_log)),
    ).pack(side="right")

    # Log pane
    log_box = scrolledtext.ScrolledText(
        root,
        height=15,
        bg="#0b0f18",
        fg="#d8e1f0",
        insertbackground="#d8e1f0",
        selectbackground=SEL_BG,
        selectforeground=SEL_FG,
        font=("TkFixedFont", 9),
        relief="flat",
        borderwidth=1,
    )
    log_box.pack(fill="both", expand=True, padx=16, pady=(4, 14))

    def poll_log():
        while True:
            try:
                line = log_q.get_nowait()
            except queue.Empty:
                break
            log_box.insert("end", line + "\n")
            log_box.see("end")
        root.after(100, poll_log)

    refresh_packs()
    check_iso_badge()
    poll_log()
    root.mainloop()
    return 0


def main() -> int:
    if len(sys.argv) >= 2 and sys.argv[1] == "--cli":
        return run_cli(sys.argv[2:])
    return launch_gui()


if __name__ == "__main__":
    sys.exit(main())
