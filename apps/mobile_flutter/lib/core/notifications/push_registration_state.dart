import 'package:flutter_riverpod/flutter_riverpod.dart';

/// Set only after the current verified session's server registration and local
/// device binding both succeed. OS permission by itself is not delivery.
final remotePushRegisteredAccountProvider = StateProvider<String?>(
  (ref) => null,
);
