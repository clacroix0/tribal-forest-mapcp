from __future__ import annotations

import json
import re
import hashlib
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

PROFILE_ID = "lf2025_evt_evc_evh_conus"
_PROFILE_DIR = Path(__file__).resolve().parent / "project_data" / "source_profiles"


class Grid(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    epsg: Literal[5070]
    resolution_m: Literal[30]
    nodata: Literal[-9999]


class EvtReference(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    directory: str = Field(pattern=r"^reference_data/landfire/[a-z0-9_-]+$")
    csv: str = Field(pattern=r"^[A-Za-z0-9_-]+\.csv$")
    provenance: str = Field(pattern=r"^[A-Za-z0-9_-]+\.source\.json$")
    source_url: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class SourceProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    schema_version: Literal[1]
    id: str
    release: str = Field(pattern=r"^LF[0-9]{4}$")
    region: Literal["CONUS"]
    product_ids: tuple[str, str, str]
    band_names: tuple[str, str, str]
    grid: Grid
    evt_reference: EvtReference


def _load_profile(directory: Path) -> SourceProfile:
    root = directory.resolve()
    path = (root / f"{PROFILE_ID}.json").resolve()
    if path.parent != root or not path.is_file() or path.stat().st_size > 16_384:
        raise ValueError(f"Missing, oversized, or escaping LANDFIRE profile: {PROFILE_ID}")

    profile = SourceProfile.model_validate_json(path.read_bytes())
    if profile.id != PROFILE_ID or profile.release != "LF2025":
        raise ValueError("This workflow currently supports only the LF2025 CONUS profile.")

    expected_products = tuple(f"{profile.release}_{role}" for role in ("EVT", "EVC", "EVH"))
    if profile.product_ids != expected_products or profile.band_names != tuple(
        f"{product}_{profile.region}" for product in expected_products
    ):
        raise ValueError("LANDFIRE profile products or band order do not match.")

    ref = profile.evt_reference
    url = urlsplit(ref.source_url)
    if not (
        url.scheme == "https"
        and url.netloc == "www.landfire.gov"
        and not url.query
        and not url.fragment
        and re.fullmatch(r"/sites/default/files/CSV/LF[0-9]{4}/[A-Za-z0-9_-]+\.csv", url.path)
        and url.path.endswith(f"/{profile.release}/{ref.csv}")
        and ref.csv == f"{profile.release}_EVT.csv"
        and ref.provenance == f"{profile.release}_EVT.source.json"
    ):
        raise ValueError("LANDFIRE profile reference does not match the approved source format.")
    return profile


PROFILE = _load_profile(_PROFILE_DIR)

def profile_sha256(profile: SourceProfile) -> str:
    """Hash the validated profile values, independent of JSON formatting."""
    payload = json.dumps(
        profile.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


PROFILE_SHA256 = profile_sha256(PROFILE)

def validate_profile_pin(
    document: dict, *, expected_id: str, expected_sha256: str
) -> None:
    """Require both saved fields to match the selected source profile."""
    if (
        document.get("product_profile") != expected_id
        or document.get("product_profile_sha256") != expected_sha256
    ):
        raise ValueError(
            "Missing or mismatched LANDFIRE profile pin. "
            "Use the original source profile for this record."
        )