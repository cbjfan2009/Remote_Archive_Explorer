#!/usr/bin/env python3
"""
Remote Archive Explorer — ZIP/ZIP64 browser for Termux and desktop Python.

Reads a remote ZIP directory using HTTP range requests and downloads only
selected members. Requires: requests, remotezip

Install:
    python -m pip install --upgrade requests remotezip

Notes:
- The remote server must support HTTP Range requests (206 Partial Content).
- ZIP/ZIP64 only. RAR/7z are not supported by this version.
- Selected members are downloaded to local storage and decompressed locally.
- Never paste credentials into the script. They are requested at runtime.
"""

from __future__ import annotations

import getpass
import os
import re
import shutil
import sys
import time
from pathlib import PurePosixPath
from urllib.parse import quote, urlsplit, urlunsplit

import requests
from remotezip import RemoteZip


APP_NAME = "Remote Archive Explorer"
DEFAULT_TIMEOUT = 60
DEFAULT_BUFFER = 1024 * 1024


def human_size(value: int) -> str:
    value = int(value)
    units = ("B", "KB", "MB", "GB", "TB")
    amount = float(value)
    for unit in units:
        if amount < 1024 or unit == units[-1]:
            return f"{amount:,.2f} {unit}"
        amount /= 1024
    return f"{amount:,.2f} TB"


def safe_member_path(name: str) -> str:
    """Reject absolute paths and traversal attempts from untrusted ZIP names."""
    normalized = name.replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    parts = PurePosixPath(normalized).parts
    if not normalized or normalized.startswith("/") or any(p in ("..", "") for p in parts):
        raise ValueError("Unsafe path in archive")
    if parts and re.match(r"^[A-Za-z]:", parts[0]):
        raise ValueError("Drive-qualified path in archive")
    return os.path.join(*parts)


def prompt_connection():
    print("\nConnection type:")
    print("  1. WebDAV server (TorBox or another WebDAV service)")
    print("  2. Direct HTTP/HTTPS ZIP URL")
    choice = input("Choose [1]: ").strip() or "1"

    if choice == "1":
        base = input("WebDAV base URL (e.g. https://webdav.torbox.app): ").strip().rstrip("/")
        remote_path = input("Full archive path (including .zip): ").strip()
        if not base.startswith(("https://", "http://")):
            raise ValueError("WebDAV URL must begin with http:// or https://")
        if not remote_path.startswith("/"):
            remote_path = "/" + remote_path
        # Encode path characters while preserving path separators.
        url = base + quote(remote_path, safe="/")
        print("\nAuthentication:")
        print("  1. Username and password")
        print("  2. Username and API key")
        print("  (For TorBox, username 'torbox' with your API key is supported.)")
        auth_user = input("Username: ").strip()
        auth_pass = getpass.getpass("Password/API key: ")
        auth = (auth_user, auth_pass)
        return url, auth
    elif choice == "2":
        url = input("Full ZIP URL: ").strip()
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ValueError("Enter a valid HTTP/HTTPS URL.")
        use_auth = input("Does this URL require HTTP Basic authentication? [y/N]: ").strip().lower()
        auth = None
        if use_auth == "y":
            auth = (
                input("Username: ").strip(),
                getpass.getpass("Password: ")
            )
        return url, auth
    else:
        raise ValueError("Choose 1 or 2.")


def check_range_support(url: str, auth):
    with requests.get(
        url,
        auth=auth,
        headers={"Range": "bytes=0-0", "Accept-Encoding": "identity"},
        stream=True,
        timeout=DEFAULT_TIMEOUT,
        allow_redirects=True,
    ) as response:
        if response.status_code != 206:
            if response.status_code == 200:
                raise RuntimeError(
                    "Server returned HTTP 200 instead of 206. It may ignore Range "
                    "requests; stop here to avoid downloading the whole archive."
                )
            if response.status_code in (401, 403):
                raise RuntimeError(f"Authentication/permission failed (HTTP {response.status_code}).")
            raise RuntimeError(f"Range test failed: HTTP {response.status_code}.")
        content_range = response.headers.get("Content-Range", "")
        match = re.search(r"/(\d+)$", content_range)
        total = int(match.group(1)) if match else None
        return total, content_range


def connect_archive(url: str, auth):
    # Use a requests session so Basic Auth and connection settings are consistent.
    session = requests.Session()
    session.auth = auth
    session.headers.update({"Accept-Encoding": "identity", "User-Agent": "RemoteArchiveExplorer/1.0"})
    archive = RemoteZip(
        url,
        session=session,
        timeout=DEFAULT_TIMEOUT,
        initial_buffer_size=DEFAULT_BUFFER,
        support_suffix_range=False,
    )
    return session, archive


def list_members(archive):
    infos = archive.infolist()
    files = [item for item in infos if not item.is_dir()]
    return infos, files


def print_page(files, page=0, page_size=40, sort_mode="name"):
    if sort_mode == "size":
        ordered = sorted(files, key=lambda x: x.file_size, reverse=True)
    elif sort_mode == "name":
        ordered = sorted(files, key=lambda x: x.filename.casefold())
    else:
        ordered = files
    total_pages = max(1, (len(ordered) + page_size - 1) // page_size)
    page = max(0, min(page, total_pages - 1))
    start = page * page_size
    subset = ordered[start:start + page_size]
    print(f"\nShowing {start + 1 if ordered else 0}-{min(start + page_size, len(ordered))} of {len(ordered)} files | page {page + 1}/{total_pages}")
    print("-" * 78)
    for idx, info in enumerate(subset, start=start + 1):
        print(f"{idx:5}  {human_size(info.file_size):>12}  {info.filename}")
    return ordered, total_pages


def parse_selection(selection: str, count: int):
    """Accepts: 1,3,5-8 or all. Returns zero-based indices."""
    selection = selection.strip().lower()
    if selection == "all":
        return list(range(count))
    chosen = set()
    for token in selection.split(","):
        token = token.strip()
        if not token:
            continue
        if "-" in token:
            left, right = token.split("-", 1)
            a, b = int(left), int(right)
            if a < 1 or b < a or b > count:
                raise ValueError(f"Invalid range: {token}")
            chosen.update(range(a - 1, b))
        else:
            n = int(token)
            if n < 1 or n > count:
                raise ValueError(f"Invalid item number: {n}")
            chosen.add(n - 1)
    return sorted(chosen)


def download_member(archive, info, destination_root):
    relative = safe_member_path(info.filename)
    output_path = os.path.join(destination_root, relative)
    os.makedirs(os.path.dirname(output_path), exist_ok=True)

    # Avoid silently overwriting an existing file.
    if os.path.exists(output_path):
        base, ext = os.path.splitext(output_path)
        suffix = 1
        while os.path.exists(f"{base} ({suffix}){ext}"):
            suffix += 1
        output_path = f"{base} ({suffix}){ext}"

    temp_path = output_path + ".part"
    transferred = 0
    started = time.time()
    last_report = started

    # RemoteZip.open() returns a readable member stream. Copy in small chunks
    # so decompressed output is written incrementally rather than accumulated.
    with archive.open(info) as source, open(temp_path, "wb") as target:
        while True:
            chunk = source.read(1024 * 1024)
            if not chunk:
                break
            target.write(chunk)
            transferred += len(chunk)
            now = time.time()
            if now - last_report >= 1.0:
                elapsed = max(now - started, 0.001)
                speed = transferred / elapsed
                pct = (transferred / info.file_size * 100) if info.file_size else 100
                print(
                    f"\r{pct:6.2f}%  {human_size(transferred)} / "
                    f"{human_size(info.file_size)}  {human_size(speed)}/s",
                    end="", flush=True
                )
                last_report = now
    os.replace(temp_path, output_path)
    elapsed = max(time.time() - started, 0.001)
    print(f"\r100.00%  {human_size(transferred)} / {human_size(info.file_size)}  "
          f"{human_size(transferred / elapsed)}/s")
    return output_path


def main():
    print(f"\n{APP_NAME}")
    print("=" * len(APP_NAME))
    print("Remote ZIP/ZIP64 browser — only selected files are transferred.\n")

    session = None
    archive = None
    try:
        url, auth = prompt_connection()
        print("\nChecking server range support...")
        remote_size, content_range = check_range_support(url, auth)
        print("Range support confirmed:", content_range)
        if remote_size is not None:
            print("Remote archive size:", human_size(remote_size))

        print("\nReading ZIP directory (this should transfer directory data only)...")
        session, archive = connect_archive(url, auth)
        all_infos, files = list_members(archive)
        total_uncompressed = sum(item.file_size for item in files)
        print(f"\nArchive opened successfully: {len(files)} files, {len(all_infos) - len(files)} directories.")
        print("Total uncompressed file size:", human_size(total_uncompressed))

        if not files:
            print("No files found in this archive.")
            return

        filtered = files
        sort_mode = "name"
        while True:
            print("\nCommands:")
            print("  l                 list current results")
            print("  s <text>          search filenames")
            print("  a                 show all files")
            print("  sort name|size    sort results")
            print("  d <numbers>       download, e.g. d 1,3,5-7")
            print("  q                 quit")
            command = input("\n> ").strip()
            if not command:
                continue
            lower = command.lower()

            if lower == "q":
                break
            elif lower == "l":
                print_page(filtered, sort_mode=sort_mode)
            elif lower == "a":
                filtered = files
                print(f"Showing all {len(filtered)} files.")
                print_page(filtered, sort_mode=sort_mode)
            elif lower.startswith("s "):
                term = command[2:].strip().casefold()
                filtered = [f for f in files if term in f.filename.casefold()]
                print(f"Found {len(filtered)} matching files.")
                print_page(filtered, sort_mode=sort_mode)
            elif lower.startswith("sort "):
                requested = lower.split(None, 1)[1].strip()
                if requested not in ("name", "size"):
                    print("Use: sort name or sort size")
                else:
                    sort_mode = requested
                    print_page(filtered, sort_mode=sort_mode)
            elif lower.startswith("d "):
                try:
                    ordered, _ = print_page(filtered, sort_mode=sort_mode)
                    selected = parse_selection(command[2:], len(ordered))
                    if not selected:
                        print("Nothing selected.")
                        continue
                    destination = input(
                        "Destination folder (e.g. /storage/emulated/0/Download/RemoteZIP): "
                    ).strip()
                    if not destination:
                        print("No destination supplied.")
                        continue
                    os.makedirs(destination, exist_ok=True)
                    free = shutil.disk_usage(destination).free
                    required = sum(ordered[i].file_size for i in selected)
                    print(f"Selected uncompressed size: {human_size(required)}")
                    print(f"Available destination space: {human_size(free)}")
                    if required > free:
                        print("Not enough free space for the selected files. Nothing downloaded.")
                        continue
                    confirm = input("Proceed? [y/N]: ").strip().lower()
                    if confirm != "y":
                        continue
                    for index in selected:
                        info = ordered[index]
                        print(f"\nDownloading: {info.filename}")
                        try:
                            saved = download_member(archive, info, destination)
                            print("Saved:", saved)
                        except Exception as exc:
                            print(f"\nFAILED: {info.filename}: {type(exc).__name__}: {exc}")
                    print("\nBatch finished.")
                except Exception as exc:
                    print("Selection error:", exc)
            else:
                print("Unknown command.")

    except KeyboardInterrupt:
        print("\nCancelled.")
    except Exception as exc:
        print(f"\nERROR: {type(exc).__name__}: {exc}")
        print("\nIf this is an authentication or URL issue, verify the WebDAV path and credentials.")
    finally:
        if archive is not None:
            try:
                archive.close()
            except Exception:
                pass
        if session is not None:
            session.close()


if __name__ == "__main__":
    main()
