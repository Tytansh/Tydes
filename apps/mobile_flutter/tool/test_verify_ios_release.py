import importlib.util
import plistlib
import tempfile
import unittest
import zipfile
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "verify_ios_release", Path(__file__).with_name("verify_ios_release.py")
)
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class ReleaseChecks(unittest.TestCase):
    def inspect(self, info_changes=None, export_changes=None, *, manifest=None):
        info = {
            "CFBundleIdentifier": release.BUNDLE_ID,
            "CFBundleVersion": "2",
            "CFBundleShortVersionString": "1.0.0",
            "DTSDKName": "iphoneos26.2",
            "DTXcode": "2630",
            "TydesRemoteNotificationsEnabled": "NO",
            "NSPhotoLibraryUsageDescription": "Choose photos and videos to share in chats.",
        }
        info.update(info_changes or {})
        info = {key: value for key, value in info.items() if value is not None}
        exported = {
            "team": {"id": release.TEAM_ID},
            "certificate": {"type": "Apple Distribution"},
            "buildNumber": "2",
            "versionNumber": "1.0.0",
            "entitlements": {
                "get-task-allow": False, "beta-reports-active": True,
                "application-identifier": f"{release.TEAM_ID}.{release.BUNDLE_ID}",
            },
        }
        exported.update(export_changes or {})
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            ipa = directory / "TYDES.ipa"
            summary = directory / "DistributionSummary.plist"
            summary.write_bytes(plistlib.dumps({ipa.name: [exported]}))
            with zipfile.ZipFile(ipa, "w") as package:
                package.writestr("Payload/Runner.app/Info.plist", plistlib.dumps(info))
                if manifest is not None:
                    package.writestr("Payload/Runner.app/PrivacyInfo.xcprivacy", plistlib.dumps(manifest))
            return release.inspect_release(ipa, summary)

    def test_distribution_is_not_confused_with_archive_development_signing(self):
        report = self.inspect(manifest={})
        self.assertTrue(report["static_checks_passed"])
        self.assertFalse(report["uploaded"])
        self.assertFalse(report["apple_online_validation_performed"])
        self.assertFalse(report["native_push_enabled"])

    def test_development_export_rejected(self):
        report = self.inspect(export_changes={"certificate": {"type": "Apple Development"}})
        self.assertFalse(report["static_checks_passed"])

    def test_debuggable_or_wrong_account_export_rejected(self):
        self.assertFalse(self.inspect(export_changes={"entitlements": {"get-task-allow": True}})["static_checks_passed"])
        self.assertFalse(self.inspect(export_changes={"team": {"id": "other"}})["static_checks_passed"])
        self.assertFalse(self.inspect({"CFBundleIdentifier": "other.app"})["static_checks_passed"])

    def test_old_sdk_and_mismatched_build_rejected(self):
        self.assertFalse(self.inspect({"DTSDKName": "iphoneos18.5"})["static_checks_passed"])
        self.assertFalse(self.inspect({"DTXcode": "1640"})["static_checks_passed"])
        self.assertFalse(self.inspect({"CFBundleVersion": "3"})["static_checks_passed"])
        self.assertFalse(self.inspect({"CFBundleShortVersionString": "invalid"})["static_checks_passed"])

    def test_mismatched_embedded_binary_signing_rejected(self):
        report = self.inspect(export_changes={"embeddedBinaries": [{
            "certificate": {"type": "Apple Development"}, "team": {"id": "other"}
        }]})
        self.assertFalse(report["static_checks_passed"])

    def test_push_cannot_be_enabled_without_production_entitlement(self):
        self.assertFalse(self.inspect({"TydesRemoteNotificationsEnabled": "YES"})["static_checks_passed"])

    def test_incomplete_privacy_manifest_rejected(self):
        report = self.inspect(manifest={"NSPrivacyAccessedAPITypes": [{"NSPrivacyAccessedAPIType": "disk"}]})
        self.assertFalse(report["static_checks_passed"])

    def test_privacy_inventory_does_not_certify_store_answers(self):
        manifest = {
            "NSPrivacyTracking": False,
            "NSPrivacyAccessedAPITypes": [{
                "NSPrivacyAccessedAPIType": "NSPrivacyAccessedAPICategoryUserDefaults",
                "NSPrivacyAccessedAPITypeReasons": ["CA92.1"],
            }],
        }
        report = self.inspect(manifest=manifest)
        self.assertTrue(report["static_checks_passed"])
        self.assertTrue(report["app_privacy_manifest_present"])
        self.assertFalse(report["privacy_answers_verified"])
        item = report["privacy_manifest_inventory"][0]
        self.assertEqual(item["path"], "PrivacyInfo.xcprivacy")
        self.assertFalse(item["tracking_declared"])
        self.assertEqual(item["accessed_apis"], manifest["NSPrivacyAccessedAPITypes"])
        self.assertFalse(self.inspect()["app_privacy_manifest_present"])

    def test_malformed_privacy_declarations_fail_closed(self):
        for manifest in (
            {"NSPrivacyAccessedAPITypes": "not-an-array"},
            {"NSPrivacyAccessedAPITypes": [42]},
            {"NSPrivacyAccessedAPITypes": [{"NSPrivacyAccessedAPIType": "disk",
                                           "NSPrivacyAccessedAPITypeReasons": "CA92.1"}]},
            {"NSPrivacyTracking": "false"},
            {"NSPrivacyTrackingDomains": [False]},
            {"NSPrivacyCollectedDataTypes": [{}]},
            {"NSPrivacyCollectedDataTypes": [{
                "NSPrivacyCollectedDataType": "purchase",
                "NSPrivacyCollectedDataTypePurposes": ["functionality"],
                "NSPrivacyCollectedDataTypeLinked": "false",
                "NSPrivacyCollectedDataTypeTracking": False,
            }]},
        ):
            with self.subTest(manifest=manifest):
                self.assertFalse(self.inspect(manifest=manifest)["static_checks_passed"])

    def test_broad_transport_exception_blocks_release(self):
        report = self.inspect({"NSAppTransportSecurity": {"NSAllowsArbitraryLoads": True}})
        self.assertFalse(report["static_checks_passed"])
        self.assertTrue(any("insecure" in item for item in report["errors"]))

    def test_export_compliance_remains_explicit_without_assuming_an_answer(self):
        report = self.inspect()
        self.assertTrue(report["static_checks_passed"])
        self.assertTrue(any("Export-compliance" in item for item in report["warnings"]))

    def test_checked_in_ios_configuration_does_not_relax_transport_security(self):
        info = plistlib.loads((Path(__file__).parents[1] / "ios/Runner/Info.plist").read_bytes())
        ats = info.get("NSAppTransportSecurity", {})
        for key in ("NSAllowsArbitraryLoads", "NSAllowsArbitraryLoadsForMedia",
                    "NSAllowsArbitraryLoadsInWebContent"):
            self.assertFalse(ats.get(key, False), key)

    def test_exported_media_picker_requires_a_real_purpose_string(self):
        for value in (None, "", "   ", 42):
            report = self.inspect({"NSPhotoLibraryUsageDescription": value})
            self.assertFalse(report["static_checks_passed"])
            self.assertFalse(report["photo_library_purpose_present"])
        self.assertTrue(self.inspect()["photo_library_purpose_present"])

    def test_source_purpose_explains_existing_features_without_new_permissions(self):
        info = plistlib.loads((Path(__file__).parents[1] / "ios/Runner/Info.plist").read_bytes())
        purpose = info["NSPhotoLibraryUsageDescription"].lower()
        for feature in ("photos", "videos", "posts", "events", "chats", "profile"):
            self.assertIn(feature, purpose)
        self.assertEqual({key for key in info if key.endswith("UsageDescription")},
                         {"NSPhotoLibraryUsageDescription"})

    def test_review_notes_use_current_controls_and_private_password_placeholders(self):
        root = Path(__file__).resolve().parents[3]
        notes = (root / "docs/app-review-notes-template.md").read_text()
        mobile = root / "apps/mobile_flutter/lib/features"
        for file, labels in (
            ("settings/profile_settings_menu.dart", ("Manage premium", "Premium active", "Blocked surfers", "Legal & support", "Delete account")),
            ("paywall/paywall_page.dart", ("Subscribe monthly", "Restore purchases", "Manage subscription")),
            ("community/community_page.dart", ("Agree & join Uluwatu", "Report message", "Block person", "Leave")),
        ):
            source = (mobile / file).read_text()
            for label in labels:
                self.assertIn(label, source)
                self.assertIn(label, notes)
        self.assertEqual(notes.count("password: `<enter only in App Store Connect>`"), 2)
        self.assertIn("Native closed-app APNs is disabled", notes)
        for suffix in ("privacy", "terms", "support"):
            self.assertIn("https://tydes.io/" + suffix, notes)


if __name__ == "__main__":
    unittest.main()
