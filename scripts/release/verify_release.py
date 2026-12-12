from __future__ import annotations

from pathlib import Path
from scripts.common.paths import calibration_record_path
import json
import argparse
import hashlib
import re
import struct
import subprocess
import sys
import tomllib

import cv2
import numpy as np
import pywintypes
import win32api
import yaml

from e7auto import __version__
from e7auto.configuration.models import LoggingConfig
from e7auto.features.blacksmith.configuration import with_blacksmith_config
from e7auto.features.penguin.configuration import CONTROLS
from e7auto.features.chaos.configuration import LOBBY_STAGE_SCENES, with_chaos_config
from e7auto.features.chaos.lineups import LINEUPS
from e7auto.configuration.loader import load_config
from e7auto.resources.manifest import load_template_manifest
from dataclasses import asdict
from scripts.common.paths import PROJECT_ROOT, CALIBRATION_DIR, create_artifact_run, finish_artifact_run
from scripts.release.native_runtime import verify_native_runtime
from scripts.release.workflow import record_validation
from scripts.release.installer import verify_registration


USAGE_GUIDE_FILENAME = "\u4f7f\u7528\u8bf4\u660e.md"
UI_ICON_SIZES = (16, 24, 32, 48, 64, 128, 256, 1024)
FORBIDDEN_RELEASE_GLOBS = (
    "cv2/opencv_videoio_ffmpeg*.dll",
    "PySide6/qt-plugins/imageformats/qpdf.dll",
    "qt6pdf.dll",
)
REQUIRED_RELEASE_FILES = (
    "winrt/_winrt_windows_foundation.pyd",
    "win32crypt.pyd",
)


def verify_forbidden_release_files(release: Path) -> list[str]:
    problems: list[str] = []
    for pattern in FORBIDDEN_RELEASE_GLOBS:
        for path in sorted(release.glob(pattern)):
            problems.append(
                f"forbidden release file was bundled: {path.relative_to(release).as_posix()}"
            )
    return problems


def verify_required_release_files(release: Path) -> list[str]:
    return [
        f"missing required release file: {relative_path}"
        for relative_path in REQUIRED_RELEASE_FILES
        if not (release / relative_path).is_file()
    ]


def verify_ui_assets(ui_dir: Path) -> list[str]:
    problems: list[str] = []
    required_pngs = {
        f"e7auto-icon-{size}.png": (size, size) for size in UI_ICON_SIZES
    }
    required_pngs["shop-card-background.png"] = None
    required_pngs["penguin-card-background.png"] = None
    required_pngs["chaos-card-background.png"] = None
    required_pngs["blacksmith-card-background.png"] = None
    for name, expected_size in required_pngs.items():
        path = ui_dir / name
        if not path.is_file():
            problems.append(f"missing UI asset: {name}")
            continue
        image = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
        if image is None or image.size == 0:
            problems.append(f"invalid UI asset: {name}")
            continue
        if expected_size is not None and (image.shape[1], image.shape[0]) != expected_size:
            problems.append(f"UI icon has wrong dimensions: {name}")

    ico_path = ui_dir / "e7auto.ico"
    if not ico_path.is_file():
        problems.append("missing UI asset: e7auto.ico")
        return problems
    try:
        with ico_path.open("rb") as stream:
            reserved, icon_type, count = struct.unpack("<HHH", stream.read(6))
            sizes: set[int] = set()
            for _ in range(count):
                width, height, _colors, _reserved, _planes, _bits, _length, _offset = struct.unpack(
                    "<BBBBHHII", stream.read(16)
                )
                decoded_width = 256 if width == 0 else width
                decoded_height = 256 if height == 0 else height
                if decoded_width == decoded_height:
                    sizes.add(decoded_width)
        if reserved != 0 or icon_type != 1:
            problems.append("invalid UI icon header: e7auto.ico")
        if not set(UI_ICON_SIZES[:-1]).issubset(sizes):
            problems.append("UI icon is missing required Windows sizes")
    except (OSError, struct.error):
        problems.append("invalid UI asset: e7auto.ico")
    return problems


def verify_template_assets(
    template_dir: Path, calibration_dir: Path = CALIBRATION_DIR
) -> list[str]:
    """Validate distributed images using source provenance kept outside the bundle."""
    problems: list[str] = []
    crop_manifest_path = calibration_record_path("manifest.yaml", calibration_dir)
    runtime_required: set[str] = set()
    profiles = ("common", "shop", "penguin", "chaos", "blacksmith")
    for profile in profiles:
        try:
            catalog_path = template_dir / profile / "manifest.json"
            registered, _ = load_template_manifest(catalog_path, (2322, 1306))
            runtime_required.update(path.relative_to(template_dir.resolve()).as_posix() for path in registered.values())
            catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
            for key, entry in {**catalog.get("retired_templates", {}), **catalog["templates"]}.items():
                source = entry.get("source", {})
                if not isinstance(source, dict) or "record" not in source:
                    continue
                relative = Path(source["record"])
                if relative.parts[:2] != ("docs", "calibration"):
                    raise ValueError(f"invalid registered source record: {profile}/{key}")
                record = (calibration_dir / Path(*relative.parts[2:])).resolve()
                if not record.is_relative_to(calibration_dir.resolve()):
                    raise ValueError(f"registered source record escapes calibration directory: {key}")
                if not record.is_file() or hashlib.sha256(record.read_bytes()).hexdigest() != source.get("record_sha256"):
                    raise ValueError(f"source record integrity mismatch: {profile}/{key}")
        except (ValueError, TypeError, KeyError, OSError) as exc:
            problems.append(str(exc))
    purchased_button_manifest_path = calibration_record_path("purchased_button_manifest.json", calibration_dir)
    single_manifest_paths = (
        calibration_record_path("main_shop_icon_manifest.yaml", calibration_dir),
        calibration_record_path("shop_refresh_button_manifest.yaml", calibration_dir),
        calibration_record_path("shop_exit_icon_manifest.yaml", calibration_dir),
    )
    multi_manifest_paths = (calibration_record_path("refresh_confirm_manifest.yaml", calibration_dir),)
    sky_stone_manifest_path = calibration_record_path("sky_stone_manifest.yaml", calibration_dir)
    sky_stone_zero_wide_manifest_path = (
        calibration_record_path("sky_stone_zero_wide_manifest.yaml", calibration_dir)
    )
    insufficient_funds_manifest_path = calibration_record_path("insufficient_funds_manifest.yaml", calibration_dir)
    insufficient_funds_live_manifest_path = (
        calibration_record_path("insufficient_funds_live_validation_manifest.yaml", calibration_dir)
    )
    client_calibration_manifest_path = calibration_record_path("client_calibration_manifest.yaml", calibration_dir)
    overlay_position_manifest_path = (
        calibration_record_path("overlay_position_calibration_manifest.yaml", calibration_dir)
    )
    for manifest_path in (
        crop_manifest_path,
        purchased_button_manifest_path,
        *single_manifest_paths,
        *multi_manifest_paths,
        sky_stone_manifest_path,
        sky_stone_zero_wide_manifest_path,
        insufficient_funds_manifest_path,
        insufficient_funds_live_manifest_path,
        client_calibration_manifest_path,
        overlay_position_manifest_path,
    ):
        if not manifest_path.is_file():
            problems.append(f"missing template manifest: {manifest_path.name}")
    if problems:
        return problems

    try:
        crop_manifest = yaml.safe_load(crop_manifest_path.read_text(encoding="utf-8"))
        expected = [entry["output_path"] for entry in crop_manifest["templates"]]
        purchased_button_manifest = json.loads(purchased_button_manifest_path.read_text(encoding="utf-8"))
        if purchased_button_manifest.get("output_path") != "shop/purchased_button.png":
            problems.append("purchased-button manifest has an unexpected output path")
        expected.append("shop/purchased_button.png")
        for manifest_path in single_manifest_paths:
            manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
            expected.append(manifest["output_path"])
        for manifest_path in multi_manifest_paths:
            manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
            expected.extend(entry["output_path"] for entry in manifest["templates"])
        sky_stone_manifest = yaml.safe_load(
            sky_stone_manifest_path.read_text(encoding="utf-8")
        )
        expected.append(sky_stone_manifest["icon"]["output_path"])
        expected.extend(
            entry["output_path"] for entry in sky_stone_manifest["digits"]
        )
        sky_stone_zero_wide_manifest = yaml.safe_load(
            sky_stone_zero_wide_manifest_path.read_text(encoding="utf-8")
        )
        wide_zero_template = sky_stone_zero_wide_manifest["template"]
        expected.append(wide_zero_template["output_path"])
        insufficient_funds_manifest = yaml.safe_load(
            insufficient_funds_manifest_path.read_text(encoding="utf-8")
        )
        insufficient_funds_live_manifest = yaml.safe_load(
            insufficient_funds_live_manifest_path.read_text(encoding="utf-8")
        )
        insufficient_template = insufficient_funds_manifest["template"]
        expected.append(insufficient_template["output_path"])
        client_calibration = yaml.safe_load(
            client_calibration_manifest_path.read_text(encoding="utf-8")
        )
        overlay_position = yaml.safe_load(
            overlay_position_manifest_path.read_text(encoding="utf-8")
        )
    except (OSError, KeyError, TypeError, json.JSONDecodeError, yaml.YAMLError) as exc:
        return [f"invalid template manifest: {exc}"]

    if client_calibration.get("baseline_client_size") != {
        "width": 2322,
        "height": 1306,
    }:
        problems.append("client calibration manifest has the wrong baseline size")
    calibrated = client_calibration.get("calibrated", {})
    if set(calibrated.get("rois", {})) != {
        "main_shop_icon",
        "shop_refresh_button",
        "shop_exit_icon",
        "refresh_confirm_prompt",
        "refresh_confirm_button",
        "inventory_list",
        "confirm_item",
        "confirm_button",
        "purchase_result",
        "sky_stone_icon",
        "sky_stone_digits",
    }:
        problems.append("client calibration manifest has unexpected partial ROIs")
    if len(calibrated.get("slots", ())) != 6:
        problems.append("client calibration manifest must describe six inventory slots")
    if calibrated.get("scroll_delta") != -120:
        problems.append("client calibration manifest has the wrong scroll delta")
    if calibrated.get("scroll_repetitions") != 6:
        problems.append("client calibration manifest has the wrong scroll repetitions")
    if {
        "scroll_interval_ms": calibrated.get("scroll_interval_ms"),
        "scroll_settle_ms": calibrated.get("scroll_settle_ms"),
        "scroll_minimum_upward_shift_px": calibrated.get(
            "scroll_minimum_upward_shift_px"
        ),
        "scroll_difference_threshold": calibrated.get("scroll_difference_threshold"),
        "scroll_minimum_changed_fraction": calibrated.get(
            "scroll_minimum_changed_fraction"
        ),
    } != {
        "scroll_interval_ms": 100,
        "scroll_settle_ms": 800,
        "scroll_minimum_upward_shift_px": 300,
        "scroll_difference_threshold": 8,
        "scroll_minimum_changed_fraction": 0.30,
    }:
        problems.append("client calibration manifest has the wrong scroll safety gates")
    live_scroll = client_calibration.get("live_scroll_validation", {})
    if not live_scroll.get("windows_admin"):
        problems.append("client calibration manifest lacks elevated scroll evidence")
    if live_scroll.get("events") != 6 or live_scroll.get("delta_per_event") != -120:
        problems.append("client calibration manifest has the wrong live scroll sequence")
    if live_scroll.get("interval_ms") != 100 or live_scroll.get("settle_ms") != 800:
        problems.append("client calibration manifest has the wrong live scroll timing")
    inventory_difference = live_scroll.get("inventory_difference", {})
    if (
        inventory_difference.get("phase_shift_y", 0.0) >= -300
        or inventory_difference.get("changed_pixel_fraction_over_8", 0.0) <= 0.30
    ):
        problems.append("client calibration manifest lacks successful scroll movement")
    if live_scroll.get("screenshots_persisted") is not False:
        problems.append("client calibration manifest has invalid screenshot persistence evidence")
    live_recognition = client_calibration.get("live_recognition_validation", {})
    if not live_recognition.get("windows_admin"):
        problems.append("client calibration manifest lacks elevated recognition evidence")
    if live_recognition.get("configured_timing") != {
        "poll_interval_ms": 100,
        "scan_timeout_ms": 3000,
        "stable_frames": 3,
    }:
        problems.append("client calibration manifest has the wrong live scan timing")
    if live_recognition.get("criteria_all_met") is not True:
        problems.append("client calibration manifest lacks successful recognition criteria")
    if live_recognition.get("screenshots_persisted") is not False:
        problems.append("client recognition evidence has invalid screenshot persistence")
    if client_calibration.get("external_calibrations", {}).get(
        "overlay_position"
    ) != overlay_position_manifest_path.name:
        problems.append("client calibration manifest lacks overlay position evidence")
    if client_calibration.get("external_calibrations", {}).get(
        "insufficient_funds"
    ) != insufficient_funds_manifest_path.name:
        problems.append("client calibration manifest lacks insufficient-funds evidence")
    if client_calibration.get("external_calibrations", {}).get(
        "insufficient_funds_live_recognition"
    ) != insufficient_funds_live_manifest_path.name:
        problems.append("client calibration manifest lacks insufficient-funds live evidence")

    if insufficient_funds_manifest.get("baseline_client_size") != {
        "width": 2322,
        "height": 1306,
    }:
        problems.append("insufficient-funds manifest has the wrong baseline size")
    if insufficient_funds_manifest.get("calibrated", {}).get(
        "purchase_result_roi"
    ) != {"x": 975, "y": 210, "width": 400, "height": 300}:
        problems.append("insufficient-funds manifest has the wrong result ROI")
    if insufficient_funds_manifest.get("positive_evidence", {}).get(
        "confidence", 0.0
    ) < 0.999:
        problems.append("insufficient-funds manifest lacks positive recognition evidence")
    if insufficient_funds_manifest.get("safety") != {
        "terminal_stop_reason": "purchase_funds_insufficient",
        "terminal_confirm_clicked": False,
        "full_client_crops_persisted": False,
    }:
        problems.append("insufficient-funds manifest has invalid terminal safety evidence")
    if (
        insufficient_funds_live_manifest.get("status")
        != "operator_confirmed_passed"
        or insufficient_funds_live_manifest.get("criteria_all_met") is not True
        or insufficient_funds_live_manifest.get("game_input_sent") is not False
        or insufficient_funds_live_manifest.get("screenshots_persisted") is not False
    ):
        problems.append("insufficient-funds live evidence is incomplete")

    if overlay_position.get("status") != "operator_confirmed":
        problems.append("overlay position was not operator confirmed")
    if overlay_position.get("client_baseline") != {
        "width": 2322,
        "height": 1306,
    }:
        problems.append("overlay position manifest has the wrong baseline size")
    client_bounds = overlay_position.get("observed_client_bounds", {})
    overlay_bounds = overlay_position.get("observed_overlay_bounds", {})
    offset = overlay_position.get("offset", {})
    expected_offset = {
        "x": overlay_bounds.get("x", 0) - client_bounds.get("x", 0),
        "y": overlay_bounds.get("y", 0) - client_bounds.get("y", 0),
    }
    if offset != expected_offset or offset != {"x": -252, "y": -145}:
        problems.append("overlay position manifest has inconsistent geometry")
    if overlay_position.get("overlay_font_size_px") != 18:
        problems.append("overlay position manifest has the wrong font size")
    if {"no_game_input_was_sent"} != set(overlay_position.get("limitations", ())):
        problems.append("overlay position manifest has unexpected limitations")

    if len(expected) != 29 or len(set(expected)) != 29:
        problems.append("template manifests must describe exactly 29 unique PNG files")
    # Historical crop records remain evidence; current filenames are owned by
    # runtime catalogs, including explicitly registered additions.
    required = runtime_required
    penguin_dir = template_dir / "penguin"
    try:
        penguin_manifest = json.loads((penguin_dir / "manifest.json").read_text(encoding="utf-8"))
        if penguin_manifest["schema_version"] != 1 or penguin_manifest["baseline"] != [2322, 1306]:
            problems.append("penguin manifest has an invalid schema or baseline")
        entries = penguin_manifest["templates"]
        if set(entries) != set(CONTROLS):
            problems.append("penguin manifest must describe exactly the 13 approved controls")
        for entry in entries.values():
            filename = entry["file"]
            if not isinstance(filename, str) or not (penguin_dir / filename).resolve().is_relative_to(penguin_dir.resolve()):
                raise ValueError("invalid penguin template path")
            required.add(f"penguin/{filename}")
            path = penguin_dir / filename
            if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
                problems.append(f"penguin template integrity mismatch: {filename}")
    except (OSError, KeyError, TypeError, ValueError, AttributeError) as exc:
        problems.append(f"invalid penguin manifest: {exc}")
    manifests = {f"{profile}/manifest.json" for profile in profiles}
    actual = {
        path.relative_to(template_dir).as_posix()
        for path in template_dir.rglob("*") if path.is_file()
    } - manifests
    for name in sorted(required - actual):
        problems.append(f"missing template asset: {name}")
    for name in sorted(actual - required):
        problems.append(f"unexpected template asset: {name}")
    for name in sorted(required & actual):
        path = template_dir / name
        if path.suffix.lower() != ".png":
            problems.append(f"unexpected template asset: {name}")
            continue
        loaded = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
        if (
            loaded is None
            or loaded.size == 0
            or loaded.ndim != 3
            or loaded.shape[2] not in (3, 4)
        ):
            problems.append(f"invalid template asset: {name}")
            continue
        if (
            loaded.shape[2] == 4
            and not np.all(loaded[:, :, 3] == 255)
            and not np.any(loaded[:, :, 3])
        ):
            problems.append(f"empty template alpha mask: {name}")
    return problems


def pe_machine(path: Path) -> int:
    with path.open("rb") as stream:
        if stream.read(2) != b"MZ":
            raise ValueError("not a PE executable")
        stream.seek(0x3C)
        pe_offset = struct.unpack("<I", stream.read(4))[0]
        stream.seek(pe_offset)
        if stream.read(4) != b"PE\0\0":
            raise ValueError("invalid PE signature")
        return struct.unpack("<H", stream.read(2))[0]


def project_version(path: Path) -> str:
    project = tomllib.loads(path.read_text(encoding="utf-8")).get("project", {})
    version = project.get("version")
    if not isinstance(version, str) or not version:
        raise RuntimeError("pyproject.toml does not contain a static project version")
    return version


def windows_version(version: str) -> tuple[int, int, int, int]:
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:[-+][0-9A-Za-z.-]+)?", version)
    if match is None:
        raise ValueError(f"unsupported project version: {version}")
    major, minor, patch = (int(value) for value in match.groups())
    return major, minor, patch, 0


def _version_tuple(
    info: dict[str, object], prefix: str
) -> tuple[int, int, int, int]:
    most = int(info[f"{prefix}VersionMS"])
    least = int(info[f"{prefix}VersionLS"])
    return (
        most >> 16,
        most & 0xFFFF,
        least >> 16,
        least & 0xFFFF,
    )


def verify_windows_versions(executable: Path, expected: str) -> list[str]:
    expected_tuple = windows_version(expected)
    try:
        info = win32api.GetFileVersionInfo(str(executable), "\\")
        file_version = _version_tuple(info, "File")
        product_version = _version_tuple(info, "Product")
    except (OSError, pywintypes.error, KeyError, TypeError, ValueError) as exc:
        return [f"unable to read executable version information: {exc}"]
    problems: list[str] = []
    if file_version != expected_tuple:
        problems.append(
            f"executable file version is {file_version}, expected {expected_tuple}"
        )
    if product_version != expected_tuple:
        problems.append(
            f"executable product version is {product_version}, expected {expected_tuple}"
        )
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify an installed release and bind it to the Setup EXE")
    parser.add_argument("--run-dir", type=Path, help="Managed release directory printed by the build script")
    parser.add_argument('--directory', type=Path, required=True, help='Actual custom installation directory')
    args = parser.parse_args()
    root = PROJECT_ROOT
    expected_version = project_version(root / "pyproject.toml")
    release = args.directory.resolve()
    executable = release / "E7auto.exe"
    problems: list[str] = []
    if not executable.is_file():
        problems.append(f"missing executable: {executable}")
    else:
        if pe_machine(executable) != 0x8664:
            problems.append("executable is not PE32+ AMD64")
        problems.extend(verify_windows_versions(executable, expected_version))
    if __version__ != expected_version:
        problems.append(
            f"source version is {__version__}, expected project version {expected_version}"
        )
    if not (release / "config" / "internal.yaml").is_file():
        problems.append("missing internal configuration")
    if not (release / "config" / "chaos.yaml").is_file():
        problems.append("missing Chaos configuration")
    else:
        try:
            base = load_config(release / "config" / "internal.yaml", template_profile="chaos")
            for lineup in LINEUPS:
                for target_stage in LOBBY_STAGE_SCENES:
                    with_chaos_config(base, lineup_id=lineup.key, target_stage=target_stage)
        except ValueError as exc:
            problems.append(f"invalid Chaos scene/resource bindings: {exc}")
    try:
        with_blacksmith_config(load_config(release / "config" / "internal.yaml", template_profile="blacksmith"))
    except ValueError as exc:
        problems.append(f"invalid blacksmith scene/resource bindings: {exc}")
    if not (release / USAGE_GUIDE_FILENAME).is_file():
        problems.append(f"missing end-user usage guide: {USAGE_GUIDE_FILENAME}")
    else:
        usage_title = (release / USAGE_GUIDE_FILENAME).read_text(
            encoding="utf-8"
        ).splitlines()[0]
        if usage_title != f"# E7auto v{expected_version} x64 使用说明":
            problems.append(
                f"end-user usage guide has the wrong version title: {usage_title}"
            )
    template_dir = release / "assets" / "templates"
    if not template_dir.is_dir():
        problems.append("missing templates directory")
    else:
        problems.extend(verify_template_assets(template_dir))
    ui_dir = release / "assets" / "ui"
    if not ui_dir.is_dir():
        problems.append("missing UI assets directory")
    else:
        problems.extend(verify_ui_assets(ui_dir))
    if any(path.name == ".venv" for path in release.rglob(".venv")):
        problems.append(".venv was bundled")
    problems.extend(verify_forbidden_release_files(release))
    problems.extend(verify_required_release_files(release))
    problems.extend(verify_native_runtime(release))
    if not problems and (release / "config" / "internal.yaml").is_file():
        config_text = (release / "config" / "internal.yaml").read_text(encoding="utf-8")
        packaged_logging = yaml.safe_load(config_text).get("logging")
        if packaged_logging != asdict(LoggingConfig()):
            problems.append("release logging configuration does not match unified defaults")
    self_check: dict[str, object] | None = None
    if not problems:
        completed = subprocess.run(
            [str(executable), "--self-check"],
            cwd=release,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if completed.returncode != 0:
            problems.append(f"compiled self-check failed: {completed.returncode} {completed.stderr.strip()}")
        if not completed.stdout.strip():
            problems.append("compiled self-check produced no JSON output")
        else:
            try:
                self_check = json.loads(completed.stdout.strip().splitlines()[-1])
            except json.JSONDecodeError as exc:
                problems.append(f"compiled self-check returned invalid JSON: {exc}")
            else:
                if self_check.get("version") != expected_version:
                    problems.append(
                        "compiled self-check version does not match pyproject.toml"
                    )
                if self_check.get("update_installation_valid") is not True:
                    problems.append(
                        "compiled self-check did not pass update installation validation: "
                        + str(self_check.get("update_installation_error") or "missing or invalid result")
                    )
    registration_problems = verify_registration(release, expected_version)
    problems.extend(registration_problems)
    report = {"release": str(release), "problems": problems, "self_check": self_check,
              "installation_verified": not registration_problems}
    if args.run_dir is not None:
        try:
            record_validation(args.run_dir, report, root)
        except (ValueError, OSError, KeyError) as exc:
            problems.append(f"cannot bind release verification to build: {exc}")
    print(json.dumps(report, indent=2))
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
