import Flutter
import UIKit
import UserNotifications

@main
@objc class AppDelegate: FlutterAppDelegate, FlutterImplicitEngineDelegate {
  private var remoteNotificationsChannel: FlutterMethodChannel?
  private var remoteNotificationsListening = false
  private var activePushRequestID: String?
  private var pendingPushResult: FlutterResult?
  private var pushRegistrationTimeout: DispatchWorkItem?
  private var pendingPushOpen: [String: String]?
  private var pushSessionGeneration = 0

  override func application(
    _ application: UIApplication,
    didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]?
  ) -> Bool {
    // Assign before launch finishes so a notification that cold-starts the
    // app is retained until Flutter is ready. This does not request permission.
    UNUserNotificationCenter.current().delegate = self
    return super.application(application, didFinishLaunchingWithOptions: launchOptions)
  }

  func didInitializeImplicitFlutterEngine(_ engineBridge: FlutterImplicitEngineBridge) {
    GeneratedPluginRegistrant.register(with: engineBridge.pluginRegistry)
    remoteNotificationsListening = false
    let channel = FlutterMethodChannel(
      name: "io.tydes/remote_notifications",
      binaryMessenger: engineBridge.applicationRegistrar.messenger()
    )
    remoteNotificationsChannel = channel
    channel.setMethodCallHandler { [weak self] call, result in
      guard let self = self else {
        result(FlutterError(code: "bridge_unavailable", message: nil, details: nil))
        return
      }
      switch call.method {
      case "startListening":
        self.remoteNotificationsListening = true
        result(nil)
      case "status":
        UNUserNotificationCenter.current().getNotificationSettings { settings in
          DispatchQueue.main.async {
            result([
              "configured": self.remotePushConfigured,
              "authorization": self.authorizationName(settings.authorizationStatus),
            ])
          }
        }
      case "requestRegistration", "resumeRegistration":
        let arguments = call.arguments as? [String: Any]
        guard let requestID = arguments?["requestId"] as? String,
              self.validIdentifier(requestID) else {
          result(FlutterError(code: "invalid_registration", message: nil, details: nil))
          return
        }
        self.registerPush(
          requestID: requestID,
          mayPrompt: call.method == "requestRegistration",
          result: result
        )
      case "takeInitialNotification":
        let notification = self.pendingPushOpen
        self.pendingPushOpen = nil
        result(notification)
      case "unregister":
        self.pushSessionGeneration += 1
        let generation = self.pushSessionGeneration
        self.invalidatePushRegistration()
        self.pendingPushOpen = nil
        UIApplication.shared.unregisterForRemoteNotifications()
        self.removeDeliveredRemoteNotifications(generation: generation) { result(nil) }
      default:
        result(FlutterMethodNotImplemented)
      }
    }
  }

  private var remotePushEnvironment: String? {
    switch Bundle.main.object(forInfoDictionaryKey: "TydesPushEnvironment") as? String {
    case "development", "sandbox": return "sandbox"
    case "production": return "production"
    default: return nil
    }
  }

  private var remotePushConfigured: Bool {
    // Separate from OS permission: a previously granted local-notification
    // permission must not silently opt an account into server delivery.
    let flag = Bundle.main.object(forInfoDictionaryKey: "TydesRemoteNotificationsEnabled")
    let enabled = (flag as? Bool) == true || (flag as? String)?.uppercased() == "YES"
    return enabled && remotePushEnvironment != nil
  }

  private func authorizationName(_ status: UNAuthorizationStatus) -> String {
    if #available(iOS 14.0, *), status == .ephemeral { return "ephemeral" }
    switch status {
    case .notDetermined: return "notDetermined"
    case .denied: return "denied"
    case .authorized: return "authorized"
    case .provisional: return "provisional"
    default: return "unsupported"
    }
  }

  private func allowedAuthorization(_ status: UNAuthorizationStatus) -> Bool {
    if status == .authorized || status == .provisional { return true }
    if #available(iOS 14.0, *), status == .ephemeral { return true }
    return false
  }

  private func registerPush(requestID: String, mayPrompt: Bool, result: @escaping FlutterResult) {
    guard remotePushConfigured else {
      result(FlutterError(
        code: "push_not_configured",
        message: "Remote notifications are not configured for this app build.",
        details: nil
      ))
      return
    }
    pushSessionGeneration += 1
    invalidatePushRegistration()
    activePushRequestID = requestID
    pendingPushResult = result
    let timeout = DispatchWorkItem { [weak self] in
      guard let self = self, self.activePushRequestID == requestID else { return }
      self.finishPushRegistration(error: "registration_timeout")
      self.activePushRequestID = nil
    }
    pushRegistrationTimeout = timeout
    DispatchQueue.main.asyncAfter(deadline: .now() + 30, execute: timeout)
    UNUserNotificationCenter.current().getNotificationSettings { [weak self] settings in
      DispatchQueue.main.async {
        guard let self = self, self.activePushRequestID == requestID else { return }
        if self.allowedAuthorization(settings.authorizationStatus) {
          UIApplication.shared.registerForRemoteNotifications()
          return
        }
        guard mayPrompt && settings.authorizationStatus == .notDetermined else {
          self.finishPushRegistration(value: ["requestId": requestID])
          self.activePushRequestID = nil
          return
        }
        UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .badge, .sound]) {
          [weak self] granted, error in
          DispatchQueue.main.async {
            guard let self = self, self.activePushRequestID == requestID else { return }
            if error != nil {
              self.finishPushRegistration(error: "authorization_failed")
              self.activePushRequestID = nil
            } else if granted {
              UIApplication.shared.registerForRemoteNotifications()
            } else {
              self.finishPushRegistration(value: ["requestId": requestID])
              self.activePushRequestID = nil
            }
          }
        }
      }
    }
  }

  private func finishPushRegistration(value: [String: Any]? = nil, error: String? = nil) {
    pushRegistrationTimeout?.cancel()
    pushRegistrationTimeout = nil
    let result = pendingPushResult
    pendingPushResult = nil
    if let error = error {
      // Never expose provider error text, token or device identifiers in logs.
      result?(FlutterError(code: error, message: nil, details: nil))
    } else {
      result?(value)
    }
  }

  private func invalidatePushRegistration() {
    activePushRequestID = nil
    finishPushRegistration(error: "registration_cancelled")
  }

  override func application(
    _ application: UIApplication,
    didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data
  ) {
    super.application(application, didRegisterForRemoteNotificationsWithDeviceToken: deviceToken)
    guard let requestID = activePushRequestID, let environment = remotePushEnvironment,
          !deviceToken.isEmpty, deviceToken.count <= 256 else { return }
    // APNs tokens are intentionally memory-only and refreshed after each
    // opted-in launch. A token is not an authenticated TYDES user identity.
    let token = deviceToken.map { String(format: "%02x", $0) }.joined()
    let value = ["requestId": requestID, "token": token, "environment": environment]
    if pendingPushResult != nil {
      finishPushRegistration(value: value)
    } else {
      remoteNotificationsChannel?.invokeMethod("tokenChanged", arguments: value)
    }
  }

  override func application(
    _ application: UIApplication,
    didFailToRegisterForRemoteNotificationsWithError error: Error
  ) {
    super.application(application, didFailToRegisterForRemoteNotificationsWithError: error)
    guard activePushRequestID != nil else { return }
    finishPushRegistration(error: "registration_failed")
    activePushRequestID = nil
  }

  override func userNotificationCenter(
    _ center: UNUserNotificationCenter,
    willPresent notification: UNNotification,
    withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void
  ) {
    if notification.request.trigger is UNPushNotificationTrigger,
       pushOpenPayload(notification.request.content.userInfo) != nil {
      // No duplicate remote banner while local/in-app alert updates run.
      completionHandler([])
      return
    }
    super.userNotificationCenter(center, willPresent: notification, withCompletionHandler: completionHandler)
  }

  override func userNotificationCenter(
    _ center: UNUserNotificationCenter,
    didReceive response: UNNotificationResponse,
    withCompletionHandler completionHandler: @escaping () -> Void
  ) {
    if response.notification.request.trigger is UNPushNotificationTrigger,
       response.actionIdentifier == UNNotificationDefaultActionIdentifier,
       let payload = pushOpenPayload(response.notification.request.content.userInfo) {
      if remoteNotificationsListening, let channel = remoteNotificationsChannel {
        channel.invokeMethod("notificationOpened", arguments: payload)
      } else {
        // One bounded cold-start payload. Flutter rechecks the current user
        // before routing; no notification title/body is persisted or returned.
        pendingPushOpen = payload
      }
      completionHandler()
      return
    }
    super.userNotificationCenter(center, didReceive: response, withCompletionHandler: completionHandler)
  }

  private func validIdentifier(_ value: String) -> Bool {
    return value.count <= 160 && value.range(of: "^[A-Za-z0-9_-]{1,160}$", options: .regularExpression) != nil
  }

  private func pushOpenPayload(_ userInfo: [AnyHashable: Any]) -> [String: String]? {
    guard let data = userInfo["tydes"] as? [String: Any],
          let type = data["type"] as? String,
          ["surf_alert", "social_activity"].contains(type) else { return nil }
    var payload = ["type": type]
    if type == "social_activity" {
      guard let activity = data["activity"] as? String,
            ["like", "repost", "event", "follow", "comment", "reply"].contains(activity) else { return nil }
      payload["activity"] = activity
    }
    var keys = ["user_id", "event_id", "installation_id", "generation"]
    if type == "surf_alert" { keys += ["alert_id", "spot_id"] }
    for key in keys {
      guard let value = data[key] as? String, validIdentifier(value) else { return nil }
      if (key == "installation_id" || key == "generation") && (value.count < 16 || value.count > 128) { return nil }
      payload[key] = value
    }
    return payload
  }

  private func removeDeliveredRemoteNotifications(generation: Int, completion: @escaping () -> Void) {
    UNUserNotificationCenter.current().getDeliveredNotifications { [weak self] notifications in
      DispatchQueue.main.async {
        guard let self = self else {
          completion()
          return
        }
        guard self.pushSessionGeneration == generation else {
          completion()
          return
        }
        let identifiers = notifications.filter {
          $0.request.trigger is UNPushNotificationTrigger &&
            self.pushOpenPayload($0.request.content.userInfo) != nil
        }.map { $0.request.identifier }
        UNUserNotificationCenter.current().removeDeliveredNotifications(withIdentifiers: identifiers)
        completion()
      }
    }
  }
}
