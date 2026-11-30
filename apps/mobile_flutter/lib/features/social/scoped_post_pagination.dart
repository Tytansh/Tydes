import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../core/network/api_models.dart';
import '../../core/network/surf_repository.dart';
import '../home/home_page.dart' show meProvider;
import 'feed_engagement.dart';
import 'feed_pagination.dart';

final profilePostPaginationProvider = StateNotifierProvider.autoDispose
    .family<FeedPaginationController, FeedPaginationState, String>((
      ref,
      userId,
    ) {
      ref.watch(accountSessionRevisionProvider);
      final refreshKey = ref.watch(socialRefreshKeyProvider);
      final owner = ref.watch(meProvider.select((me) => me.valueOrNull?.id));
      final repository = ref.watch(surfRepositoryProvider);
      return FeedPaginationController(
        accountId: owner,
        loadPage: (cursor) =>
            repository.fetchProfileFeedPage(userId, cursor: cursor),
        onPageLoaded: (page, preserved) => applyFeedPageEngagement(
          ref,
          page,
          accountId: owner,
          refreshKey: refreshKey,
          preservePostIds: preserved,
        ),
      );
    });

final profilePostPagesProvider = FutureProvider.autoDispose
    .family<List<SocialPostModel>, String>((ref, userId) async {
      final controller = ref.watch(
        profilePostPaginationProvider(userId).notifier,
      );
      return AccountScopedFeedPosts(
        accountId: controller.accountId,
        posts: await controller.refreshInitial(),
      );
    });

typedef TravelEventScope = ({String country, String? region, String? area});

bool isUpcomingTravelEvent(SocialPostModel post, {DateTime? now}) {
  if ((post.postType != 'surf_plan' && post.postType != 'looking_for_buddy') ||
      post.meetupDate == null) {
    return false;
  }
  final start = DateTime.tryParse(post.meetupDate!);
  final end = DateTime.tryParse(post.meetupEndDate ?? post.meetupDate!);
  final current = now ?? DateTime.now();
  final today = DateTime(current.year, current.month, current.day);
  return start != null && end != null && !end.isBefore(today);
}

final travelEventPaginationProvider = StateNotifierProvider.autoDispose
    .family<FeedPaginationController, FeedPaginationState, TravelEventScope>((
      ref,
      scope,
    ) {
      ref.watch(accountSessionRevisionProvider);
      final refreshKey = ref.watch(socialRefreshKeyProvider);
      final owner = ref.watch(meProvider.select((me) => me.valueOrNull?.id));
      final repository = ref.watch(surfRepositoryProvider);
      return FeedPaginationController(
        accountId: owner,
        loadPage: (cursor) => repository.fetchTravelEventsPage(
          country: scope.country,
          region: scope.region,
          area: scope.area,
          cursor: cursor,
        ),
        onPageLoaded: (page, preserved) => applyFeedPageEngagement(
          ref,
          page,
          accountId: owner,
          refreshKey: refreshKey,
          preservePostIds: preserved,
        ),
      );
    });

final travelEventPagesProvider = FutureProvider.autoDispose
    .family<List<SocialPostModel>, TravelEventScope>((ref, scope) async {
      final controller = ref.watch(
        travelEventPaginationProvider(scope).notifier,
      );
      return AccountScopedFeedPosts(
        accountId: controller.accountId,
        posts: await controller.refreshInitial(),
      );
    });

/// Appending never replaces existing cards or their editable comment state.
class PostPaginationFooter extends StatelessWidget {
  const PostPaginationFooter({
    super.key,
    required this.state,
    required this.controller,
  });
  final FeedPaginationState state;
  final FeedPaginationController controller;

  @override
  Widget build(BuildContext context) {
    if (!state.initialized) return const SizedBox.shrink();
    if (state.isLoadingMore) {
      return const Padding(
        padding: EdgeInsets.all(18),
        child: Center(
          child: SizedBox.square(
            dimension: 22,
            child: CircularProgressIndicator(strokeWidth: 2),
          ),
        ),
      );
    }
    if (state.error != null) {
      return Center(
        child: TextButton.icon(
          onPressed: () => unawaited(controller.retry()),
          icon: const Icon(Icons.refresh),
          label: const Text('Retry loading more'),
        ),
      );
    }
    if (!state.canLoadMore) return const SizedBox.shrink();
    return Center(
      child: TextButton(
        onPressed: () => unawaited(controller.loadMore()),
        child: const Text('Load more'),
      ),
    );
  }
}
