"""Automated Cricsheet archive and register downloader with local caching."""

from __future__ import annotations

from pathlib import Path

import httpx

CRICSHEET_BASE_URL = "https://cricsheet.org/downloads"
CRICSHEET_PEOPLE_URL = "https://cricsheet.org/register/people.csv"

CRICSHEET_BUNDLES: dict[str, str] = {
    "tests": f"{CRICSHEET_BASE_URL}/tests_json.zip",
    "odis": f"{CRICSHEET_BASE_URL}/odis_json.zip",
    "t20is": f"{CRICSHEET_BASE_URL}/t20s_json.zip",
    "ipl": f"{CRICSHEET_BASE_URL}/ipl_json.zip",
    "bbl": f"{CRICSHEET_BASE_URL}/bbl_json.zip",
    "psl": f"{CRICSHEET_BASE_URL}/psl_json.zip",
    "cpl": f"{CRICSHEET_BASE_URL}/cpl_json.zip",
    "sa20": f"{CRICSHEET_BASE_URL}/sat_json.zip",
    "mlc": f"{CRICSHEET_BASE_URL}/mlc_json.zip",
    "hundred": f"{CRICSHEET_BASE_URL}/hnd_json.zip",
    "all": f"{CRICSHEET_BASE_URL}/all_json.zip",
}


def download_cricsheet_bundle(
    bundle_name: str,
    dest_dir: str | Path,
    *,
    force: bool = False,
    timeout: float = 120.0,
    client: httpx.Client | None = None,
) -> Path:
    """Download a Cricsheet JSON zip bundle into dest_dir and return its path."""
    key = bundle_name.strip().lower()
    if key not in CRICSHEET_BUNDLES:
        valid = ", ".join(sorted(CRICSHEET_BUNDLES))
        raise ValueError(f"Unknown Cricsheet bundle {bundle_name!r}. Valid: {valid}")

    url = CRICSHEET_BUNDLES[key]
    out_dir = Path(dest_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{key}_json.zip"

    if target.exists() and not force:
        return target

    owns_client = client is None
    http = client or httpx.Client(timeout=timeout, follow_redirects=True)
    try:
        with http.stream("GET", url) as resp:
            resp.raise_for_status()
            tmp_target = target.with_suffix(".zip.part")
            with tmp_target.open("wb") as fh:
                for chunk in resp.iter_bytes(chunk_size=65536):
                    fh.write(chunk)
            tmp_target.replace(target)
    finally:
        if owns_client:
            http.close()
    return target


def download_people_register(
    dest_dir: str | Path,
    *,
    force: bool = False,
    timeout: float = 60.0,
    client: httpx.Client | None = None,
) -> Path:
    """Download Cricsheet's canonical people.csv register."""
    out_dir = Path(dest_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / "people.csv"
    if target.exists() and not force:
        return target

    owns_client = client is None
    http = client or httpx.Client(timeout=timeout, follow_redirects=True)
    try:
        resp = http.get(CRICSHEET_PEOPLE_URL)
        resp.raise_for_status()
        target.write_bytes(resp.content)
    finally:
        if owns_client:
            http.close()
    return target
