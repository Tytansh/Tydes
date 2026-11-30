import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../core/network/surf_repository.dart';

/// Changed only after confirmed inbox/read actions, never an optimistic clear.
final inboxCountsRefreshKeyProvider = StateProvider<int>((ref) => 0);

/// The app shell sets this only for a foreground, signed-in account.
final inboxForegroundAccountProvider = StateProvider<String?>((ref) => null);

class InboxUnreadCounts {
  const InboxUnreadCounts({
    required this.accountId,
    this.messages = 0,
    this.notifications = 0,
  });
  final String? accountId;
  final int messages;
  final int notifications;
  int get total => messages + notifications;
}

class InboxUnreadApi {
  InboxUnreadApi(this._dio);
  final Dio _dio;

  Future<InboxUnreadCounts> fetch(String accountId) async {
    final results = await Future.wait([
      _dio.get<Map<String, dynamic>>('/messages/unread-count'),
      _dio.get<Map<String, dynamic>>('/social/notifications/unread-count'),
    ]);
    int count(Response<Map<String, dynamic>> response) {
      final value = response.data?['unread_count'];
      if (response.data?['user_id'] != accountId ||
          value is! int ||
          value < 0) {
        throw StateError('Unread counts were not confirmed for this account.');
      }
      return value;
    }

    return InboxUnreadCounts(
      accountId: accountId,
      messages: count(results[0]),
      notifications: count(results[1]),
    );
  }
}

final inboxUnreadApiProvider = Provider(
  (ref) => InboxUnreadApi(ref.watch(dioProvider)),
);

final inboxUnreadCountsProvider = FutureProvider<InboxUnreadCounts>((ref) {
  final accountId = ref.watch(inboxForegroundAccountProvider);
  ref.watch(inboxCountsRefreshKeyProvider);
  if (accountId == null) {
    return const InboxUnreadCounts(accountId: null);
  }
  return ref.watch(inboxUnreadApiProvider).fetch(accountId);
});

InboxUnreadCounts watchInboxCounts(WidgetRef ref, String? accountId) {
  final counts = ref.watch(inboxUnreadCountsProvider).valueOrNull;
  if (accountId == null || counts?.accountId != accountId) {
    return const InboxUnreadCounts(accountId: null);
  }
  return counts!;
}

/// A pill grows for 12/120/etc instead of clipping digits into a fixed circle.
class InboxUnreadBadge extends StatelessWidget {
  const InboxUnreadBadge({
    super.key,
    required this.count,
    required this.child,
    this.offset,
  });
  final int count;
  final Widget child;
  final Offset? offset;
  @override
  Widget build(BuildContext context) => Badge(
    isLabelVisible: count > 0,
    offset: offset,
    backgroundColor: Theme.of(context).colorScheme.error,
    textColor: Theme.of(context).colorScheme.onError,
    label: Text('$count', key: ValueKey('unread-count-$count')),
    child: child,
  );
}

/// A toolbar action owns the complete unread pill, not an overflowing badge
/// anchored to a platform-density-dependent [IconButton] box.
class InboxHeaderAction extends StatelessWidget {
  const InboxHeaderAction({
    super.key,
    required this.count,
    required this.tooltip,
    required this.icon,
    required this.onPressed,
  });

  final int count;
  final String tooltip;
  final Widget icon;
  final VoidCallback onPressed;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    return SizedBox.square(
      dimension: 48,
      child: IconButton(
        tooltip: tooltip,
        onPressed: onPressed,
        padding: EdgeInsets.zero,
        constraints: const BoxConstraints.tightFor(width: 48, height: 48),
        iconSize: 48,
        icon: SizedBox.square(
          dimension: 48,
          child: Stack(
            children: [
              Positioned.fill(
                child: Center(
                  child: IconTheme.merge(
                    data: const IconThemeData(size: 24),
                    child: icon,
                  ),
                ),
              ),
              if (count > 0)
                PositionedDirectional(
                  top: 2,
                  bottom: 0,
                  start: 0,
                  end: 0,
                  child: IgnorePointer(
                    child: FittedBox(
                      fit: BoxFit.scaleDown,
                      alignment: AlignmentDirectional.topEnd,
                      child: Badge(
                        backgroundColor: scheme.error,
                        textColor: scheme.onError,
                        label: Text(
                          '$count',
                          key: ValueKey('unread-count-$count'),
                        ),
                      ),
                    ),
                  ),
                ),
            ],
          ),
        ),
      ),
    );
  }
}
