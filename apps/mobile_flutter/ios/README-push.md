# Native remote notification setup

The APNs bridge is implemented without Firebase or another delivery SDK. It is
disabled in ordinary builds until the Apple capability and server connection
are ready. Local/in-app notifications are independent of APNs.

1. Enable **Push Notifications** for the existing app identifier in Apple
   Developer and regenerate the app's development/distribution provisioning
   profiles. Do not create a different app identifier.
2. Configure the backend's APNs provider using server-only credentials. The
   signing key must never enter Flutter assets, Xcode configuration, Git, or a
   client build. Follow the backend push-delivery documentation for its exact
   environment variables and operator activation gates.
3. Copy `Flutter/PushNotifications.xcconfig.example` to the ignored
   `Flutter/PushNotifications.local.xcconfig` in the controlled build checkout.
   That selects `RunnerPush.entitlements`; the default remains
   `Runner.entitlements` so existing profiles/builds do not break prematurely.
4. Inspect the built/signed app's `aps-environment` entitlement. Debug uses
   `development` (APNs sandbox), and Profile/Release use `production`; Xcode
   chooses the actual entitlement from the provisioning profile. The embedded
   `TydesPushEnvironment` must match it. Do not infer success from a simulator
   build or from OS notification permission alone.
5. On a physical iPhone, opt in from TYDES settings, verify one controlled alert
   while the app is closed, revoke permission, and switch accounts. Verify that
   the old account stops receiving and opening its alerts cannot route the new
   account. Unregister the old server subscription before ending its session.

The client does not persist APNs tokens or request OS permission automatically.
Previously opted-in accounts should call `resumeRegistration()` each launch to
obtain the current device token without a new permission prompt. Native results
carry a request generation; logout invalidates pending results and token-change
callbacks. Notification taps expose only bounded identifiers, never arbitrary
URLs or a private message preview, and the authenticated controller must match
the recipient before navigation.

Apple's APNs registration and entitlements references:

- <https://developer.apple.com/documentation/usernotifications/registering-your-app-with-apns>
- <https://developer.apple.com/documentation/bundleresources/entitlements/aps-environment>
- <https://docs.flutter.dev/platform-integration/platform-channels>
