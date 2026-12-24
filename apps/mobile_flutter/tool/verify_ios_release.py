"""Read-only checks of an exported TYDES IPA; not Apple's online validation."""

import argparse
import json
import plistlib
import re
import zipfile
from pathlib import Path


MAX_PLIST_BYTES = 1024 * 1024
BUNDLE_ID = "com.tytaneth.surftravel"
TEAM_ID = "727ZS9SN44"


def inspect_privacy_manifest(name: str, manifest: dict) -> dict:
    """Inventory declarations, not inferred app behaviour or App Privacy answers."""
    def entries(key: str) -> list:
        value = manifest.get(key, [])
        if not isinstance(value, list):
            raise ValueError("Privacy manifest array has an invalid type")
        return value

    def strings(value: object) -> bool:
        return isinstance(value, list) and all(
            isinstance(item, str) and bool(item.strip()) for item in value
        )

    accessed = entries("NSPrivacyAccessedAPITypes")
    collected = entries("NSPrivacyCollectedDataTypes")
    domains = entries("NSPrivacyTrackingDomains")
    if not strings(domains):
        raise ValueError("Privacy manifest tracking domains must be strings")
    tracking = manifest.get("NSPrivacyTracking")
    if tracking is not None and not isinstance(tracking, bool):
        raise ValueError("Privacy manifest tracking flag must be boolean")
    for entry in accessed:
        if not isinstance(entry, dict):
            raise ValueError("Privacy manifest API entry must be a dictionary")
        category = entry.get("NSPrivacyAccessedAPIType")
        reasons = entry.get("NSPrivacyAccessedAPITypeReasons")
        if not isinstance(category, str) or not category.strip() or not strings(reasons) or not reasons:
            raise ValueError("Privacy manifest has an incomplete required-reason entry")
    for entry in collected:
        if not isinstance(entry, dict):
            raise ValueError("Privacy manifest collected-data entry must be a dictionary")
        kind = entry.get("NSPrivacyCollectedDataType")
        purposes = entry.get("NSPrivacyCollectedDataTypePurposes")
        if not isinstance(kind, str) or not kind.strip() or not strings(purposes) or not purposes:
            raise ValueError("Privacy manifest has an incomplete collected-data entry")
        for key in ("NSPrivacyCollectedDataTypeLinked", "NSPrivacyCollectedDataTypeTracking"):
            if not isinstance(entry.get(key), bool):
                raise ValueError("Privacy manifest collected-data flags must be boolean")
    return {
        "path": name,
        "tracking_declared": tracking,
        "tracking_domains": domains,
        "accessed_apis": accessed,
        "collected_data": collected,
    }


def inspect_release(ipa: Path, summary: Path) -> dict:
    errors: list[str] = []
    warnings: list[str] = []
    with zipfile.ZipFile(ipa) as package:
        candidates = [
            name for name in package.namelist()
            if re.fullmatch(r"Payload/[^/]+\.app/Info\.plist", name)
        ]
        if len(candidates) != 1:
            raise ValueError("Expected exactly one top-level iOS app in the IPA")

        def read_plist(name: str) -> dict:
            member = package.getinfo(name)
            if member.file_size > MAX_PLIST_BYTES:
                raise ValueError("IPA property list exceeds the inspection limit")
            value = plistlib.loads(package.read(member))
            if not isinstance(value, dict):
                raise ValueError("Expected a dictionary property list")
            return value

        info = read_plist(candidates[0])
        app_prefix = candidates[0].removesuffix("Info.plist")
        manifests = [
            name for name in package.namelist()
            if name.startswith(app_prefix) and name.endswith("/PrivacyInfo.xcprivacy")
        ]
        inventory = []
        if len(manifests) != len(set(manifests)):
            errors.append("Duplicate privacy manifest paths in IPA")
        for name in sorted(set(manifests)):
            try:
                inventory.append(inspect_privacy_manifest(
                    name.removeprefix(app_prefix), read_plist(name)
                ))
            except ValueError as exc:
                errors.append(str(exc))

    if summary.stat().st_size > MAX_PLIST_BYTES:
        raise ValueError("Distribution summary exceeds the inspection limit")
    exported = plistlib.loads(summary.read_bytes())
    apps = exported.get(ipa.name, [])
    if len(apps) != 1:
        raise ValueError("Distribution summary must match this IPA filename")
    app = apps[0]
    entitlements = app.get("entitlements", {})
    if info.get("CFBundleIdentifier") != BUNDLE_ID:
        errors.append("Unexpected app bundle identifier")
    if app.get("team", {}).get("id") != TEAM_ID:
        errors.append("Unexpected signing team")
    if app.get("certificate", {}).get("type") != "Apple Distribution":
        errors.append("IPA export is not signed with Apple Distribution")
    if entitlements.get("get-task-allow") is not False:
        errors.append("IPA export must disable debugger attachment")
    if entitlements.get("beta-reports-active") is not True:
        errors.append("IPA export lacks the beta reporting entitlement")
    if entitlements.get("application-identifier") != f"{TEAM_ID}.{BUNDLE_ID}":
        errors.append("Unexpected signed application identifier")
    if not re.fullmatch(r"\d+\.\d+\.\d+", str(info.get("CFBundleShortVersionString", ""))):
        errors.append("Expected a three-component marketing version")
    if app.get("versionNumber") != info.get("CFBundleShortVersionString"):
        errors.append("Export summary and IPA marketing versions differ")
    if str(app.get("buildNumber")) != str(info.get("CFBundleVersion")):
        errors.append("Export summary and IPA build numbers differ")
    build = str(info.get("CFBundleVersion", ""))
    if not re.fullmatch(r"[1-9][0-9]{0,3}(?:\.[0-9]{1,2}){0,2}", build):
        errors.append("Build number is not a supported numeric CFBundleVersion")
    sdk = re.fullmatch(r"iphoneos(\d+)(?:\.\d+)*", info.get("DTSDKName", ""))
    if not sdk or int(sdk.group(1)) < 26:
        errors.append("Submission requires an iOS 26-or-newer SDK")
    try:
        supported_xcode = int(info.get("DTXcode", "0")) >= 2600
    except (TypeError, ValueError):
        supported_xcode = False
    if not supported_xcode:
        errors.append("Submission requires Xcode 26 or newer")
    for binary in app.get("embeddedBinaries", []):
        if binary.get("certificate", {}).get("type") != "Apple Distribution":
            errors.append("An embedded binary is not distribution-signed in the export summary")
        if binary.get("team", {}).get("id") != TEAM_ID:
            errors.append("An embedded binary has an unexpected signing team")
    if info.get("NSAppTransportSecurity", {}).get("NSAllowsArbitraryLoads") is True:
        errors.append("Broad insecure-networking exception must be removed from the release")
    photo_purpose = info.get("NSPhotoLibraryUsageDescription")
    photo_purpose_present = isinstance(photo_purpose, str) and bool(photo_purpose.strip())
    if not photo_purpose_present:
        errors.append("Photo/video selection requires a non-empty photo-library purpose description")
    if "ITSAppUsesNonExemptEncryption" not in info:
        warnings.append("Export-compliance declaration remains for App Store Connect; no answer was assumed")
    if not manifests:
        warnings.append("No privacy manifests found; inspect app and third-party SDK requirements")
    enabled = info.get("TydesRemoteNotificationsEnabled")
    native_push = enabled is True or str(enabled).upper() == "YES"
    if native_push and entitlements.get("aps-environment") != "production":
        errors.append("Enabled native push requires the production APNs entitlement")
    return {
        "static_checks_passed": not errors,
        "bundle_id": info.get("CFBundleIdentifier"),
        "version": info.get("CFBundleShortVersionString"),
        "build": build,
        "sdk": info.get("DTSDKName"),
        "privacy_manifest_count": len(manifests),
        "app_privacy_manifest_present": app_prefix + "PrivacyInfo.xcprivacy" in manifests,
        "privacy_manifest_inventory": inventory,
        "privacy_answers_verified": False,
        "photo_library_purpose_present": photo_purpose_present,
        "native_push_enabled": native_push,
        "errors": errors,
        "warnings": warnings,
        "apple_online_validation_performed": False,
        "signatures_cryptographically_verified": False,
        "uploaded": False,
        "scope": "IPA metadata and export-summary consistency only; not store approval or device testing",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ipa", type=Path)
    parser.add_argument("--summary", required=True, type=Path)
    args = parser.parse_args()
    try:
        report = inspect_release(args.ipa, args.summary)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, zipfile.BadZipFile,
            plistlib.InvalidFileException) as exc:
        print(json.dumps({"static_checks_passed": False, "error_type": type(exc).__name__}))
        return 1
    print(json.dumps(report, indent=2))
    return 0 if report["static_checks_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
