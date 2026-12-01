#!/usr/bin/env python3
"""Validate Aura OS's machine-readable per-architecture hardware matrix."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MATRIX = REPOSITORY_ROOT / "hardware" / "compatibility-matrix.json"
REQUIRED_ARCHITECTURES = {"x86_64", "aarch64", "riscv64"}
CAPABILITY_STATUSES = {"qemu_validated", "under_review", "not_tested"}
COMPONENT_STATUSES = {"qemu_only", "physical_validated", "not_tested"}
PHYSICAL_STATUSES = {"validated", "not_tested"}


def validate_matrix(data: Any) -> list[str]:
    """Return validation errors; an empty list means the matrix is consistent."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["top-level matrix must be a JSON object"]
    if data.get("schema_version") != 1:
        errors.append("schema_version must be 1")
    if not isinstance(data.get("reviewed_on"), str) or not data["reviewed_on"]:
        errors.append("reviewed_on must be a non-empty ISO date string")

    policy = data.get("support_policy")
    if not isinstance(policy, dict):
        errors.append("support_policy must be an object")
    else:
        for key in ("architecture_level", "physical_support_requires", "never_infer_from"):
            if not policy.get(key):
                errors.append(f"support_policy.{key} must be populated")

    architectures = data.get("architectures")
    if not isinstance(architectures, list):
        return errors + ["architectures must be a list"]

    ids = [item.get("id") for item in architectures if isinstance(item, dict)]
    if len(ids) != len(architectures):
        errors.append("every architecture entry must be an object")
    if len(ids) != len(set(ids)):
        errors.append("architecture ids must be unique")
    if set(ids) != REQUIRED_ARCHITECTURES:
        errors.append(
            "architectures must contain exactly x86_64, aarch64, and riscv64"
        )

    for arch in architectures:
        if not isinstance(arch, dict):
            continue
        arch_id = str(arch.get("id", "<unknown>"))
        prefix = f"architectures[{arch_id}]"
        if not arch.get("debian_arch"):
            errors.append(f"{prefix}.debian_arch is required")

        physical = arch.get("physical_support")
        if not isinstance(physical, dict):
            errors.append(f"{prefix}.physical_support must be an object")
        else:
            status = physical.get("status")
            devices = physical.get("reference_devices")
            if status not in PHYSICAL_STATUSES:
                errors.append(f"{prefix}.physical_support.status is invalid")
            if not isinstance(devices, list):
                errors.append(f"{prefix}.physical_support.reference_devices must be a list")
            elif status == "validated" and not devices:
                errors.append(
                    f"{prefix} cannot claim physical validation without a named reference device"
                )
            elif status == "not_tested" and devices:
                errors.append(
                    f"{prefix} must not list reference devices as validated while status is not_tested"
                )

        profiles = arch.get("qemu_profiles")
        if not isinstance(profiles, list) or not profiles:
            errors.append(f"{prefix}.qemu_profiles must be a non-empty list")
            profile_ids: set[str] = set()
        else:
            profile_ids = set()
            for profile in profiles:
                if not isinstance(profile, dict):
                    errors.append(f"{prefix}.qemu_profiles entries must be objects")
                    continue
                profile_id = profile.get("id")
                if not isinstance(profile_id, str) or not profile_id:
                    errors.append(f"{prefix} has a QEMU profile without an id")
                    continue
                if profile_id in profile_ids:
                    errors.append(f"{prefix} has duplicate QEMU profile id {profile_id}")
                profile_ids.add(profile_id)
                for key in (
                    "qemu_binary", "machine", "cpu_model", "acceleration",
                    "firmware", "boot_method", "console",
                ):
                    if not profile.get(key):
                        errors.append(f"{prefix}.qemu_profiles[{profile_id}].{key} is required")
                for key in ("memory_mib", "vcpus"):
                    value = profile.get(key)
                    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                        errors.append(
                            f"{prefix}.qemu_profiles[{profile_id}].{key} must be a positive integer"
                        )
                if not isinstance(profile.get("devices"), list):
                    errors.append(f"{prefix}.qemu_profiles[{profile_id}].devices must be a list")

        capabilities = arch.get("capabilities")
        if not isinstance(capabilities, list) or not capabilities:
            errors.append(f"{prefix}.capabilities must be a non-empty list")
        else:
            capability_ids: set[str] = set()
            for capability in capabilities:
                if not isinstance(capability, dict):
                    errors.append(f"{prefix}.capabilities entries must be objects")
                    continue
                capability_id = capability.get("id")
                if not isinstance(capability_id, str) or not capability_id:
                    errors.append(f"{prefix} has a capability without an id")
                    continue
                if capability_id in capability_ids:
                    errors.append(f"{prefix} has duplicate capability id {capability_id}")
                capability_ids.add(capability_id)
                status = capability.get("status")
                if status not in CAPABILITY_STATUSES:
                    errors.append(f"{prefix}.capabilities[{capability_id}].status is invalid")
                elif status == "qemu_validated":
                    profile_id = capability.get("profile")
                    if profile_id not in profile_ids:
                        errors.append(
                            f"{prefix}.capabilities[{capability_id}] references an unknown QEMU profile"
                        )
                    evidence = capability.get("evidence")
                    if not isinstance(evidence, list) or not evidence or not all(evidence):
                        errors.append(
                            f"{prefix}.capabilities[{capability_id}] needs non-empty evidence"
                        )
                elif status == "under_review":
                    prs = capability.get("tracking_prs")
                    if not isinstance(prs, list) or not prs or any(
                        not isinstance(number, int) or number <= 0 for number in prs
                    ):
                        errors.append(
                            f"{prefix}.capabilities[{capability_id}] needs positive tracking_prs"
                        )
                elif status == "not_tested" and not capability.get("required_follow_up"):
                    errors.append(
                        f"{prefix}.capabilities[{capability_id}] needs required_follow_up"
                    )

        components = arch.get("hardware_components")
        if not isinstance(components, list) or not components:
            errors.append(f"{prefix}.hardware_components must be a non-empty list")
        else:
            component_ids: set[str] = set()
            for component in components:
                if not isinstance(component, dict):
                    errors.append(f"{prefix}.hardware_components entries must be objects")
                    continue
                component_id = component.get("id")
                if not isinstance(component_id, str) or not component_id:
                    errors.append(f"{prefix} has a hardware component without an id")
                    continue
                if component_id in component_ids:
                    errors.append(f"{prefix} has duplicate component id {component_id}")
                component_ids.add(component_id)
                status = component.get("status")
                if status not in COMPONENT_STATUSES:
                    errors.append(f"{prefix}.hardware_components[{component_id}].status is invalid")
                evidence = component.get("evidence")
                if not isinstance(evidence, list):
                    errors.append(f"{prefix}.hardware_components[{component_id}].evidence must be a list")
                elif status in {"qemu_only", "physical_validated"} and not evidence:
                    errors.append(
                        f"{prefix}.hardware_components[{component_id}] needs evidence for {status}"
                    )

    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--matrix",
        type=Path,
        default=DEFAULT_MATRIX,
        help=f"matrix JSON file (default: {DEFAULT_MATRIX})",
    )
    args = parser.parse_args()

    try:
        data = json.loads(args.matrix.read_text(encoding="utf-8"))
    except OSError as exc:
        print(f"error: cannot read {args.matrix}: {exc}", file=sys.stderr)
        return 2
    except json.JSONDecodeError as exc:
        print(f"error: invalid JSON in {args.matrix}: {exc}", file=sys.stderr)
        return 2

    errors = validate_matrix(data)
    if errors:
        for error in errors:
            print(f"error: {error}", file=sys.stderr)
        return 1

    print("Aura OS hardware compatibility matrix: valid")
    for arch in sorted(data["architectures"], key=lambda item: item["id"]):
        qemu_count = sum(
            capability["status"] == "qemu_validated"
            for capability in arch["capabilities"]
        )
        pending_count = sum(
            capability["status"] == "under_review"
            for capability in arch["capabilities"]
        )
        not_tested_count = sum(
            capability["status"] == "not_tested"
            for capability in arch["capabilities"]
        )
        print(
            f"{arch['id']}: QEMU-validated={qemu_count}, "
            f"under-review={pending_count}, not-tested={not_tested_count}, "
            f"physical={arch['physical_support']['status']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
