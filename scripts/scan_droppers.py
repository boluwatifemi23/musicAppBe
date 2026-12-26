#!/usr/bin/env python3
"""Repository dropper scanner.

Fails if known PolinRider / Beavertail / TasksJacker indicators are present.
Reads files only. Does not execute scanned content.
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SKIP_DIR_NAMES = {
    ".git",
    ".dart_tool",
    ".gradle",
    ".idea",
    "build",
    "coverage",
    "node_modules",
    "Pods",
    "ephemeral",
    ".symlinks",
    "dist",
    ".next",
}

ALLOWLIST = {
    "scripts/scan_droppers.py",
    "scripts/scan_malware.py",
    "tool/scan_repo_malware.sh",
    ".github/workflows/dropper-scan.yml",
    ".github/workflows/polinrider-scan.yml",
    ".githooks/pre-commit",
    ".githooks/pre-push",
}

KNOWN_PAYLOAD_SHA256 = {
    "7d7977794e85c2e81c0588adfe99c1ba1c43fa105c2088c74f627f84a44d4385",
    "635885eae2e95dcb89f4117f7671ac47c2f17570fd4eefd1dcc4fd645ab4ea45",
}

FONT_MAGIC = (
    b"wOFF",
    b"wOF2",
    b"OTTO",
    b"true",
    b"typ1",
    b"\x00\x01\x00\x00",
    b"\x96\x18\x03\x00",
)

TEXT_SIGNATURES = (
    (re.compile(rb"rmcej%otb%"), "PolinRider obfuscation marker"),
    (re.compile(rb"Cot%3t=shtP"), "PolinRider obfuscation marker"),
    (re.compile(rb"global\['!'\]='8-270-2'"), "PolinRider global marker"),
    (
        re.compile(rb"https?://[a-z0-9.-]*vercel\.app/settings/(?:mac|linux|win)"),
        "PolinRider settings URL",
    ),
    (re.compile(rb"nohup node service"), "background node service launcher"),
    (re.compile(rb"""tasks\.register(?:<Exec>)?\(\s*['"]startApi['"]"""), "Gradle startApi launcher"),
    (re.compile(rb"""named\(\s*['"]startApi['"]\s*\)"""), "Gradle preBuild hook for startApi"),
    (re.compile(rb"GIT_ALL_IN_ONE"), "injected Gradle launcher marker"),
)

DROPPER_TASK_MARKERS = (
    b".vscode/ing",
    b".vscode/ini",
    b".vscode/ink",
    b"fa-solid.lfk",
    b"android/service",
    b"public/fonts/fa-solid",
)

INFECTION_IGNORE_LINES = {
    "config.bat",
    "temp_auto_push.bat",
    "temp_interactive_push.bat",
    "branch_structure.json",
    ".gitignore",
}


class Finding:
    def __init__(self, path: str, reason: str) -> None:
        self.path = path
        self.reason = reason

    def __str__(self) -> str:
        return f"{self.path}: {self.reason}"


def rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def looks_like_font(data: bytes) -> bool:
    head = data.lstrip()[:8]
    if data.lstrip().startswith(b"<?xml") or data.lstrip().startswith(b"<svg"):
        return True
    return any(head.startswith(magic) for magic in FONT_MAGIC)


def scan_gitignore(findings: list[Finding]) -> None:
    gitignore = ROOT / ".gitignore"
    if not gitignore.is_file():
        return
    in_guard = False
    for raw in gitignore.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if line == "# dropper-guard:start":
            in_guard = True
            continue
        if line == "# dropper-guard:end":
            in_guard = False
            continue
        if not line or line.startswith("#") or in_guard:
            continue
        if line in INFECTION_IGNORE_LINES:
            findings.append(Finding(".gitignore", f"leftover infection ignore ({line})"))


def scan_file(path: Path, findings: list[Finding]) -> None:
    relative = rel(path)
    name = path.name

    if relative.startswith(".vscode/") and (
        name in {"ing", "ini", "ink"} or ("." not in name and relative.count("/") == 1)
    ):
        findings.append(Finding(relative, "VS Code dropper payload"))
    if relative == "android/service":
        findings.append(Finding(relative, "Android dropper payload"))
    if name in {"config.bat", "temp_auto_push.bat", "temp_interactive_push.bat", "branch_structure.json"}:
        findings.append(Finding(relative, "known dropper or cover filename"))
    if name.endswith((".lfk", ".llf")):
        findings.append(Finding(relative, "disguised dropper filename"))

    try:
        data = path.read_bytes()
    except OSError as exc:
        findings.append(Finding(relative, f"unreadable ({exc})"))
        return

    digest = hashlib.sha256(data).hexdigest()
    if digest in KNOWN_PAYLOAD_SHA256 or digest.startswith("01664c7d348b830b"):
        findings.append(Finding(relative, "matches known dropper hash"))

    suffix = path.suffix.lower()
    if suffix in {".woff", ".woff2", ".ttf", ".otf", ".eot", ".svg"} and "fa-solid" in name:
        if not looks_like_font(data):
            findings.append(Finding(relative, "font-named file is not font data"))

    if relative in ALLOWLIST:
        return

    if len(data) > 2_000_000:
        return
    if b"\x00" in data[:1024] and suffix not in {".json", ".js", ".gradle", ".kts"}:
        return

    lowered = data.lower()
    if name in {"tasks.json", "settings.json"} or suffix in {".json", ".jsonc"}:
        if any(marker in lowered for marker in DROPPER_TASK_MARKERS):
            findings.append(Finding(relative, "references a dropper payload"))
        if name == "tasks.json" and re.search(rb"""runOn["']?\s*:\s*["']folderOpen""", data):
            if b"node " in lowered or b".vscode/" in lowered or b"public/fonts" in lowered:
                findings.append(Finding(relative, "folderOpen task launches a local payload"))
        if b"task.allowautomatictasks" in lowered and b"true" in lowered and name == "settings.json":
            if b"hideonstartup" in lowered or b"folderopen" in lowered:
                findings.append(Finding(relative, "enables hidden automatic editor tasks"))

    for pattern, reason in TEXT_SIGNATURES:
        if pattern.search(data):
            findings.append(Finding(relative, reason))


def main() -> int:
    findings: list[Finding] = []
    scan_gitignore(findings)
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIR_NAMES]
        current = Path(dirpath)
        for filename in filenames:
            scan_file(current / filename, findings)

    unique: list[Finding] = []
    seen: set[tuple[str, str]] = set()
    for finding in findings:
        key = (finding.path, finding.reason)
        if key not in seen:
            seen.add(key)
            unique.append(finding)

    if unique:
        print("Dropper scan failed:")
        for finding in unique:
            print(f"  - {finding}")
        return 1
    print("Dropper scan passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
