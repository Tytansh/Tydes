import 'dart:async';
import 'dart:math';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:url_launcher/url_launcher.dart';

import '../../app/router.dart';
import '../../core/network/api_error_message.dart';
import '../../core/network/chat_media_models.dart';
import '../../core/network/surf_repository.dart';
import '../../core/widgets/retained_tab_stack.dart';
import '../social/social_profile.dart';
import '../social/chat_media_widgets.dart';
import '../trips/trips_page.dart';
import 'community_api.dart';
import 'community_calendar.dart';

class CommunityPage extends ConsumerStatefulWidget {
  const CommunityPage({super.key});
  @override
  ConsumerState<CommunityPage> createState() => _CommunityPageState();
}

class _CommunityPageState extends ConsumerState<CommunityPage> {
  int _section = 0;
  Timer? _guideTimer;

  @override
  void initState() {
    super.initState();
    _guideTimer = Timer.periodic(const Duration(minutes: 15), (_) {
      if (mounted &&
          _section == 0 &&
          ref.read(currentTabProvider) == 2 &&
          WidgetsBinding.instance.lifecycleState == AppLifecycleState.resumed &&
          TickerMode.valuesOf(context).enabled &&
          (ModalRoute.of(context)?.isCurrent ?? true)) {
        ref.invalidate(communityGuideProvider);
      }
    });
  }

  @override
  void dispose() {
    _guideTimer?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    ref.listen<int>(currentTabProvider, (previous, next) {
      if (next == 2 && previous != 2) ref.invalidate(communityGuideProvider);
    });
    final revision = ref.watch(accountSessionRevisionProvider);
    return Scaffold(
      appBar: AppBar(
        title: const FittedBox(
          fit: BoxFit.scaleDown,
          alignment: Alignment.centerLeft,
          child: Text('Community'),
        ),
        actions: [
          Padding(
            padding: const EdgeInsets.only(right: 8),
            child: PopupMenuButton<String>(
              tooltip: 'Choose community',
              onSelected: (_) {},
              itemBuilder: (_) => const [
                CheckedPopupMenuItem(
                  value: 'uluwatu',
                  checked: true,
                  child: Text('Uluwatu · Bali'),
                ),
                PopupMenuItem<String>(
                  enabled: false,
                  child: Text('More spots coming soon'),
                ),
              ],
              child: Container(
                constraints: BoxConstraints(
                  maxWidth: MediaQuery.sizeOf(context).width < 360 ? 158 : 190,
                ),
                padding: const EdgeInsets.symmetric(
                  horizontal: 10,
                  vertical: 10,
                ),
                decoration: BoxDecoration(
                  border: Border.all(
                    color: Theme.of(context).colorScheme.outlineVariant,
                  ),
                  borderRadius: BorderRadius.circular(12),
                ),
                child: const Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Icon(Icons.location_on_outlined, size: 16),
                    SizedBox(width: 5),
                    Flexible(
                      child: Text(
                        'Uluwatu · Bali',
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(fontSize: 14),
                      ),
                    ),
                    SizedBox(width: 4),
                    Icon(Icons.expand_more, size: 18),
                  ],
                ),
              ),
            ),
          ),
        ],
      ),
      body: Column(
        children: [
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
            child: Row(
              children: [
                for (final (i, label) in [
                  'What’s on',
                  'Explore',
                  'Chat',
                  'Stays & travel',
                ].indexed)
                  Expanded(
                    child: Padding(
                      padding: const EdgeInsets.symmetric(horizontal: 2),
                      child: TextButton(
                        style: TextButton.styleFrom(
                          minimumSize: const Size(0, 60),
                          padding: const EdgeInsets.symmetric(
                            horizontal: 4,
                            vertical: 8,
                          ),
                          backgroundColor: _section == i
                              ? Theme.of(context).colorScheme.primaryContainer
                              : null,
                          foregroundColor: _section == i
                              ? Theme.of(context).colorScheme.onPrimaryContainer
                              : null,
                          shape: RoundedRectangleBorder(
                            borderRadius: BorderRadius.circular(14),
                          ),
                        ),
                        onPressed: () => setState(() => _section = i),
                        child: Text(
                          label,
                          textAlign: TextAlign.center,
                          style: const TextStyle(fontSize: 13),
                        ),
                      ),
                    ),
                  ),
              ],
            ),
          ),
          Expanded(
            child: RetainedTabStack(
              key: ValueKey(revision),
              index: _section,
              children: [
                const _GuidePage(),
                const _GuidePage(explore: true),
                _CommunityChat(active: _section == 2),
                const TripsPage(embedded: true),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

class _GuidePage extends ConsumerWidget {
  const _GuidePage({this.explore = false});
  final bool explore;

  @override
  Widget build(BuildContext context, WidgetRef ref) => ref
      .watch(communityGuideProvider)
      .when(
        loading: () =>
            const Center(child: CircularProgressIndicator(strokeWidth: 2)),
        error: (error, _) =>
            _LoadError(error, () => ref.invalidate(communityGuideProvider)),
        data: (guide) {
          Future<void> refresh() async {
            ref.invalidate(communityGuideProvider);
            await ref.read(communityGuideProvider.future);
          }

          if (!explore) {
            return CommunityCalendar(
              guide: guide,
              onRefresh: refresh,
              onVenue: (row) => showModalBottomSheet<void>(
                context: context,
                isScrollControlled: true,
                showDragHandle: true,
                builder: (context) => SafeArea(
                  child: SingleChildScrollView(
                    padding: const EdgeInsets.all(16),
                    child: _VenueCard(
                      row,
                      checked: guide['checked_on'] as String,
                    ),
                  ),
                ),
              ),
            );
          }
          return RefreshIndicator(
            onRefresh: refresh,
            child: ListView(
              key: const PageStorageKey('community-explore'),
              padding: const EdgeInsets.fromLTRB(16, 8, 16, 32),
              children: [
                const _SectionTitle('Explore Bali'),
                const Text(
                  'Cliffs, waterfalls and island trips. Check access before travelling.',
                ),
                const _Notice(
                  icon: Icons.warning_amber_rounded,
                  text:
                      'No verified cliff-jump operator in Uluwatu is listed yet. These are travel ideas, not permission to jump. A surf or tide forecast cannot establish safe jumping conditions.',
                ),
                for (final raw in guide['explore'] as List)
                  _ExploreCard(
                    Map<String, dynamic>.from(raw as Map),
                    checked: guide['checked_on'] as String,
                  ),
              ],
            ),
          );
        },
      );
}

class _Panel extends StatelessWidget {
  const _Panel({required this.child});
  final Widget child;
  @override
  Widget build(BuildContext context) => Container(
    width: double.infinity,
    padding: const EdgeInsets.all(20),
    decoration: BoxDecoration(
      color: Theme.of(context).colorScheme.surfaceContainerLow,
      borderRadius: BorderRadius.circular(22),
      border: Border.all(color: Theme.of(context).colorScheme.outlineVariant),
    ),
    child: child,
  );
}

class _SectionTitle extends StatelessWidget {
  const _SectionTitle(this.text);
  final String text;
  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.symmetric(vertical: 12),
    child: Text(
      text,
      style: Theme.of(
        context,
      ).textTheme.titleLarge?.copyWith(fontWeight: FontWeight.w700),
    ),
  );
}

class _Notice extends StatelessWidget {
  const _Notice({required this.icon, required this.text});
  final IconData icon;
  final String text;
  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.symmetric(vertical: 10),
    child: Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Icon(icon, size: 20, color: Theme.of(context).colorScheme.primary),
        const SizedBox(width: 10),
        Expanded(child: Text(text)),
      ],
    ),
  );
}

Future<void> _open(BuildContext context, String url) async {
  final uri = Uri.tryParse(url);
  if (uri == null || uri.scheme != 'https' || uri.host.isEmpty) return;
  try {
    if (await launchUrl(uri, mode: LaunchMode.externalApplication)) return;
  } catch (_) {
    /* Keep the app usable if an external browser cannot open. */
  }
  if (context.mounted) {
    ScaffoldMessenger.of(context).showSnackBar(
      const SnackBar(content: Text('Could not open that link. Try again.')),
    );
  }
}

class _VenueCard extends StatelessWidget {
  const _VenueCard(this.row, {required this.checked});
  final CommunityJson row;
  final String checked;
  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.only(bottom: 14),
    child: _Panel(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            '${row['stay_style'] ?? row['category']} · ${row['area']}',
            style: Theme.of(context).textTheme.bodySmall,
          ),
          const SizedBox(height: 8),
          Text(
            row['name'] as String,
            style: Theme.of(
              context,
            ).textTheme.titleLarge?.copyWith(fontWeight: FontWeight.w800),
          ),
          if (row['title'] != null) ...[
            const SizedBox(height: 8),
            Text(
              row['title'] as String,
              style: Theme.of(context).textTheme.titleMedium,
            ),
            Text(
              row['dated'] == true
                  ? 'Dated programme · ${row['date']}'
                  : 'Usual weekly night · ${row['time']}',
              style: TextStyle(color: Theme.of(context).colorScheme.primary),
            ),
          ],
          const SizedBox(height: 10),
          if (row['recommended'] == true)
            const Text(
              'Local recommendation · confirm tonight’s programme directly.',
            ),
          if (row['lineup_checked_at'] != null)
            Text(
              'Programme checked ${row['lineup_checked_at']} · official calendar',
              style: Theme.of(context).textTheme.bodySmall,
            ),
          Text(row['description'] as String),
          const SizedBox(height: 8),
          Text(row['note'] as String),
          const SizedBox(height: 12),
          Text(
            '${row['verification']} · checked ${row['source_checked_on'] ?? checked}',
            style: Theme.of(context).textTheme.bodySmall,
          ),
          Wrap(
            spacing: 10,
            runSpacing: 4,
            children: [
              TextButton.icon(
                onPressed: () => _open(
                  context,
                  (row['lineup_source_url'] ?? row['official_url']) as String,
                ),
                icon: const Icon(Icons.open_in_new, size: 16),
                label: Text(
                  row['category'] == 'Hostel'
                      ? 'Official property'
                      : 'Venue programme',
                ),
              ),
              TextButton(
                onPressed: () => _open(context, row['source_url'] as String),
                child: Text('Source: ${row['source_label']}'),
              ),
            ],
          ),
        ],
      ),
    ),
  );
}

class _ExploreCard extends StatelessWidget {
  const _ExploreCard(this.row, {required this.checked});
  final CommunityJson row;
  final String checked;
  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.only(bottom: 14),
    child: _Panel(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            row['area'] as String,
            style: TextStyle(
              color: Theme.of(context).colorScheme.primary,
              fontWeight: FontWeight.w700,
            ),
          ),
          const SizedBox(height: 8),
          Text(
            row['name'] as String,
            style: Theme.of(context).textTheme.titleLarge,
          ),
          const SizedBox(height: 6),
          Text(
            row['kind'] as String,
            style: Theme.of(context).textTheme.labelLarge,
          ),
          const SizedBox(height: 10),
          Text(row['description'] as String),
          _Notice(
            icon: Icons.warning_amber_rounded,
            text: row['warning'] as String,
          ),
          Text(
            '${row['verification']} · checked $checked',
            style: Theme.of(context).textTheme.bodySmall,
          ),
          Wrap(
            spacing: 10,
            children: [
              TextButton.icon(
                onPressed: () => _open(context, row['source_url'] as String),
                icon: const Icon(Icons.open_in_new, size: 16),
                label: Text(row['source_label'] as String),
              ),
              TextButton(
                onPressed: () => _open(
                  context,
                  'https://www.google.com/maps/search/?api=1&query=${Uri.encodeComponent('${row['name']} Bali')}',
                ),
                child: const Text('Area map'),
              ),
            ],
          ),
        ],
      ),
    ),
  );
}

class _LoadError extends StatelessWidget {
  const _LoadError(this.error, this.retry);
  final Object? error;
  final VoidCallback retry;
  @override
  Widget build(BuildContext context) => Center(
    child: Padding(
      padding: const EdgeInsets.all(24),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          Text(friendlyErrorMessage(error)),
          const SizedBox(height: 12),
          FilledButton(onPressed: retry, child: const Text('Try again')),
        ],
      ),
    ),
  );
}

class _CommunityChat extends ConsumerStatefulWidget {
  const _CommunityChat({required this.active});
  final bool active;
  @override
  ConsumerState<_CommunityChat> createState() => _CommunityChatState();
}

class _CommunityChatState extends ConsumerState<_CommunityChat>
    with WidgetsBindingObserver {
  final _draft = TextEditingController();
  final _scroll = ScrollController();
  CommunityJson? _status;
  List<CommunityJson> _messages = [];
  int? _before;
  bool _loading = true, _busy = false, _reading = false;
  Object? _error;
  String? _clientId, _retryText, _retryAttachment;
  Timer? _timer;
  int _membershipEpoch = 0;
  late final CommunityApi _api = ref.read(communityApiProvider);
  late final int _revision = ref.read(accountSessionRevisionProvider);

  bool get _current =>
      mounted && ref.read(accountSessionRevisionProvider) == _revision;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    unawaited(_loadStatus());
    _timer = Timer.periodic(const Duration(seconds: 20), (_) {
      if (mounted &&
          widget.active &&
          TickerMode.valuesOf(context).enabled &&
          ref.read(currentTabProvider) == 2 &&
          (ModalRoute.of(context)?.isCurrent ?? true) &&
          WidgetsBinding.instance.lifecycleState == AppLifecycleState.resumed &&
          _status?['joined'] == true) {
        unawaited(_read());
      }
    });
  }

  @override
  void dispose() {
    _timer?.cancel();
    WidgetsBinding.instance.removeObserver(this);
    _draft.dispose();
    _scroll.dispose();
    super.dispose();
  }

  Future<void> _loadStatus() async {
    try {
      final status = await _api.status();
      if (!_current) return;
      setState(() {
        _status = status;
        _error = null;
        _loading = false;
        if (status['joined'] != true) {
          _messages = [];
          _membershipEpoch++;
        }
      });
      if (status['joined'] == true) await _read(initial: true);
    } catch (error) {
      if (_current) {
        setState(() {
          _error = error;
          _loading = false;
        });
      }
    }
  }

  Future<void> _read({bool older = false, bool initial = false}) async {
    if (_reading || !_current) return;
    _reading = true;
    final epoch = _membershipEpoch;
    final previousExtent = _scroll.hasClients
        ? _scroll.position.maxScrollExtent
        : 0.0;
    final previousOffset = _scroll.hasClients ? _scroll.offset : 0.0;
    final bottom = !_scroll.hasClients || _scroll.position.extentAfter < 100;
    try {
      final page = await _api.messages(before: older ? _before : null);
      if (!_current ||
          epoch != _membershipEpoch ||
          _status?['joined'] != true) {
        return;
      }
      final incoming = [
        for (final row in page['messages'] as List)
          Map<String, dynamic>.from(row as Map),
      ];
      setState(() {
        final earlier = !initial && !older && incoming.isNotEmpty
            ? _messages
                  .where(
                    (m) =>
                        (m['sequence'] as int) <
                        (incoming.first['sequence'] as int),
                  )
                  .toList()
            : <CommunityJson>[];
        _messages = older
            ? [...incoming, ..._messages]
            : [...earlier, ...incoming];
        // A bounded page avoids retaining an unbounded chat history in memory.
        if (_messages.length > 150) {
          _messages = _messages.sublist(_messages.length - 150);
        }
        if (older || initial || earlier.isEmpty) {
          _before = page['next_before'] as int?;
        }
        if (_messages.length >= 150) _before = null;
        _error = null;
      });
      if (!older && (initial || bottom)) {
        WidgetsBinding.instance.addPostFrameCallback((_) {
          if (_current && _scroll.hasClients) {
            _scroll.jumpTo(_scroll.position.maxScrollExtent);
          }
        });
      } else if (older) {
        WidgetsBinding.instance.addPostFrameCallback((_) {
          if (_current && _scroll.hasClients) {
            _scroll.jumpTo(
              (previousOffset +
                      _scroll.position.maxScrollExtent -
                      previousExtent)
                  .clamp(0, _scroll.position.maxScrollExtent),
            );
          }
        });
      }
    } catch (error) {
      if (_current) setState(() => _error = error);
    } finally {
      _reading = false;
    }
  }

  Future<void> _membership(bool join) async {
    if (_busy) return;
    setState(() => _busy = true);
    _membershipEpoch++;
    try {
      final status = await (join ? _api.join() : _api.leave());
      if (!_current) return;
      setState(() {
        _status = status;
        _messages = [];
        _before = null;
        _error = null;
      });
      if (join) {
        await _read(initial: true);
      } else {
        _draft.clear();
        _clientId = null;
        _retryText = null;
        _retryAttachment = null;
      }
    } catch (error) {
      if (_current) setState(() => _error = error);
    } finally {
      if (_current) setState(() => _busy = false);
    }
  }

  Future<void> _send(String text, String? attachmentId) async {
    if (_busy || !_current || _status?['joined'] != true) {
      throw StateError('Reopen the community chat before sending.');
    }
    if (text != _retryText || attachmentId != _retryAttachment) {
      _clientId =
          '${DateTime.now().microsecondsSinceEpoch}_${Random.secure().nextInt(1 << 32)}';
      _retryText = text;
      _retryAttachment = attachmentId;
    }
    setState(() => _busy = true);
    try {
      await _api.send(text, _clientId!, attachmentId: attachmentId);
      if (!_current) throw StateError('Your account changed. Reopen the chat.');
      _clientId = null;
      _retryText = null;
      _retryAttachment = null;
      await _read(initial: true);
    } catch (error) {
      if (_current) setState(() => _error = error);
      rethrow;
    } finally {
      if (_current) setState(() => _busy = false);
    }
  }

  Future<void> _action(String action, CommunityJson row) async {
    if (_busy) return;
    if (action == 'profile') {
      context.push('/profile/${Uri.encodeComponent(row['user_id'] as String)}');
      return;
    }
    final input = TextEditingController();
    final approved = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(
          action == 'report'
              ? 'Report message'
              : action == 'block'
              ? 'Block this person?'
              : 'Delete message?',
        ),
        content: action == 'report'
            ? TextField(
                controller: input,
                maxLength: 500,
                minLines: 2,
                maxLines: 4,
                decoration: const InputDecoration(labelText: 'What happened?'),
              )
            : Text(
                action == 'block'
                    ? 'Their messages will be hidden from you. You can manage blocked people in settings.'
                    : 'This removes your message from the room.',
              ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: const Text('Cancel'),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(context, true),
            child: Text(
              action == 'report'
                  ? 'Report'
                  : action == 'block'
                  ? 'Block'
                  : 'Delete',
            ),
          ),
        ],
      ),
    );
    final reason = input.text.trim();
    // Dialog exit animation may still reference its controller.
    Future<void>.delayed(const Duration(seconds: 1), input.dispose);
    if (approved != true ||
        !_current ||
        (action == 'report' && reason.isEmpty)) {
      return;
    }
    setState(() => _busy = true);
    try {
      if (action == 'report') {
        await _api.report(row['id'] as String, reason);
      } else if (action == 'block') {
        if (!await blockSocialUser(ref, row['user_id'] as String)) {
          throw StateError('Could not block this person. Try again.');
        }
      } else {
        await _api.delete(row['id'] as String);
      }
      if (!mounted) return;
      if (!_current) return;
      if (action == 'report') {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('Report sent to TYDES for review.')),
        );
      }
      await _read(initial: true);
    } catch (error) {
      if (_current) setState(() => _error = error);
    } finally {
      if (_current) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    if (_loading) {
      return const Center(child: CircularProgressIndicator(strokeWidth: 2));
    }
    if (_status == null) return _LoadError(_error, _loadStatus);
    final joined = _status!['joined'] == true;
    final userId = _status!['user_id'];
    return Column(
      children: [
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 8, 8, 8),
          child: Row(
            children: [
              const Icon(Icons.forum_outlined),
              const SizedBox(width: 12),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      'Uluwatu community',
                      style: Theme.of(context).textTheme.titleMedium,
                    ),
                    Text(
                      '${_status!['member_count']} members · community chat',
                      style: Theme.of(context).textTheme.bodySmall,
                    ),
                  ],
                ),
              ),
              IconButton(
                tooltip: 'Refresh community',
                onPressed: _busy ? null : _loadStatus,
                icon: const Icon(Icons.refresh),
              ),
              if (joined)
                TextButton(
                  onPressed: _busy ? null : () => _membership(false),
                  child: const Text('Leave'),
                ),
            ],
          ),
        ),
        if (_error != null)
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 16),
            child: Row(
              children: [
                Expanded(child: Text(friendlyErrorMessage(_error))),
                TextButton(
                  onPressed: _busy ? null : () => _read(),
                  child: const Text('Retry'),
                ),
              ],
            ),
          ),
        if (!joined)
          Expanded(
            child: SingleChildScrollView(
              padding: const EdgeInsets.all(16),
              child: _Panel(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    const _SectionTitle('Make plans with people nearby.'),
                    const Text(
                      'Join to read and send messages, photos and videos. Your name and everything you share will be visible to other members. This is a community room, not a private DM.',
                    ),
                    const SizedBox(height: 14),
                    const Text(
                      'Be respectful. No harassment, spam, illegal sales or unsafe jumping advice. Report or block people when needed. TYDES may remove messages or restrict accounts.',
                    ),
                    const SizedBox(height: 14),
                    const Text(
                      'Messages are visible for up to 30 days, with a bounded room history. Share one photo or short video per message. No automatic room-wide push notifications.',
                    ),
                    const SizedBox(height: 20),
                    FilledButton.icon(
                      onPressed: _busy ? null : () => _membership(true),
                      icon: const Icon(Icons.groups_outlined),
                      label: Text(_busy ? 'Joining…' : 'Agree & join Uluwatu'),
                    ),
                  ],
                ),
              ),
            ),
          )
        else ...[
          Expanded(
            child: _messages.isEmpty
                ? const Center(
                    child: Padding(
                      padding: EdgeInsets.all(24),
                      child: Text(
                        'No messages yet. Say hello or share a plan for Uluwatu.',
                      ),
                    ),
                  )
                : ListView.builder(
                    controller: _scroll,
                    padding: const EdgeInsets.fromLTRB(16, 8, 16, 16),
                    itemCount: _messages.length + 1,
                    itemBuilder: (context, index) {
                      if (index == 0) {
                        return _before == null
                            ? const SizedBox.shrink()
                            : Center(
                                child: TextButton(
                                  onPressed: _reading
                                      ? null
                                      : () => _read(older: true),
                                  child: const Text('Load earlier messages'),
                                ),
                              );
                      }
                      final row = _messages[index - 1];
                      final mine = row['user_id'] == userId;
                      final date = baliNow(
                        DateTime.parse(row['created_at'] as String),
                      );
                      final label =
                          '${date.day}/${date.month}/${date.year} · ${date.hour.toString().padLeft(2, '0')}:${date.minute.toString().padLeft(2, '0')} WITA';
                      return Padding(
                        key: ValueKey(row['id']),
                        padding: const EdgeInsets.only(bottom: 12),
                        child: _Panel(
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Row(
                                children: [
                                  Expanded(
                                    child: InkWell(
                                      onTap: () => _action('profile', row),
                                      child: Text(
                                        '${row['author_name'] ?? 'Member'}${mine ? ' · You' : ''}',
                                        style: const TextStyle(
                                          fontWeight: FontWeight.w700,
                                        ),
                                      ),
                                    ),
                                  ),
                                  PopupMenuButton<String>(
                                    tooltip: 'Message options',
                                    onSelected: (action) =>
                                        _action(action, row),
                                    itemBuilder: (_) => [
                                      const PopupMenuItem(
                                        value: 'profile',
                                        child: Text('View profile'),
                                      ),
                                      if (mine)
                                        const PopupMenuItem(
                                          value: 'delete',
                                          child: Text('Delete message'),
                                        ),
                                      if (!mine) ...[
                                        const PopupMenuItem(
                                          value: 'report',
                                          child: Text('Report message'),
                                        ),
                                        const PopupMenuItem(
                                          value: 'block',
                                          child: Text('Block person'),
                                        ),
                                      ],
                                    ],
                                  ),
                                ],
                              ),
                              if (row['attachment'] is Map) ...[
                                ChatMediaBubble(
                                  attachment: ChatMediaAttachment.fromJson(
                                    Map<String, dynamic>.from(
                                      row['attachment'] as Map,
                                    ),
                                  ),
                                  ownerId: userId as String,
                                  conversationType: 'community',
                                  conversationId: 'uluwatu',
                                ),
                                const SizedBox(height: 8),
                              ],
                              if ((row['text'] as String).isNotEmpty)
                                Text(row['text'] as String),
                              const SizedBox(height: 8),
                              Text(
                                label,
                                style: Theme.of(context).textTheme.bodySmall,
                              ),
                            ],
                          ),
                        ),
                      );
                    },
                  ),
          ),
          SafeArea(
            top: false,
            child: Padding(
              padding: const EdgeInsets.fromLTRB(16, 4, 12, 10),
              child: ChatMessageComposer(
                key: ValueKey('$userId:$_membershipEpoch'),
                ownerId: userId as String,
                conversationType: 'community',
                conversationId: 'uluwatu',
                controller: _draft,
                maxLength: 600,
                hintText: 'Message Uluwatu…',
                onSend: _send,
              ),
            ),
          ),
        ],
      ],
    );
  }
}
