import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../app/router.dart';
import '../../core/network/api_error_message.dart';
import '../../core/network/api_models.dart';
import '../../core/network/surf_repository.dart';
import '../../core/widgets/feed_refresh_indicator.dart';
import '../home/home_page.dart' show meProvider, socialProfilesProvider;
import 'social_feed.dart';
import 'social_profile.dart';
import 'scoped_post_pagination.dart';

final _publicProfileBundleProvider = FutureProvider.autoDispose
    .family<_PublicProfileBundle, String>((ref, userId) async {
      ref.watch(accountSessionRevisionProvider);
      final repository = ref.watch(surfRepositoryProvider);
      // Navigation already passed the verified account gate. Reuse that account
      // and the feed's catalog rather than downloading/decoding both again.
      final me = await ref.watch(meProvider.future);
      if (!me.emailVerified) {
        throw StateError('Verify your email to view profiles.');
      }
      final results = await Future.wait([
        repository.fetchFriends(),
        ref.watch(profilePostPagesProvider(userId).future),
        ref.watch(travelFeedSpotsProvider.future),
        ref.watch(socialProfilesProvider.future),
      ]);
      return _PublicProfileBundle(
        me: me,
        friends: results[0] as List<FriendProfileModel>,
        posts: results[1] as List<SocialPostModel>,
        spots: results[2] as List<SpotModel>,
        socialProfiles: results[3] as List<SocialProfileModel>,
      );
    });

class PublicProfilePage extends ConsumerWidget {
  const PublicProfilePage({
    super.key,
    required this.userId,
    this.initialPostId,
    this.seedProfile,
  });

  final String userId;
  final String? initialPostId;
  final PublicProfilePreview? seedProfile;

  Future<void> _refreshProfile(WidgetRef ref) async {
    ref.invalidate(socialProfilesProvider);
    ref.invalidate(profilePostPagesProvider(userId));
    ref.invalidate(_publicProfileBundleProvider(userId));
    await Future.wait([ref.read(_publicProfileBundleProvider(userId).future)]);
  }

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final bundle = ref.watch(_publicProfileBundleProvider(userId));
    final pages = ref.watch(profilePostPaginationProvider(userId));
    final account = ref.watch(meProvider);
    ref.watch(socialRelationshipHydrationProvider);
    // FutureProvider retains previous data while dependencies reload. Never
    // display a previous account's private posts during an account switch.
    final previous = bundle.valueOrNull;
    final staleAccount =
        previous != null &&
        (account.hasError ||
            account.valueOrNull?.emailVerified != true ||
            previous.me.id != account.valueOrNull?.id);
    final visibleBundle = staleAccount
        ? bundle.hasError
              ? AsyncError<_PublicProfileBundle>(
                  bundle.error!,
                  bundle.stackTrace ?? StackTrace.empty,
                )
              : const AsyncLoading<_PublicProfileBundle>()
        : bundle;
    final loadedData = visibleBundle.valueOrNull;
    final headerProfile = loadedData == null
        ? seedProfile
        : _buildResolvedProfile(userId, seedProfile, loadedData);
    final headerIsMe = loadedData?.me.id == userId;

    return Scaffold(
      appBar: AppBar(
        title: const Text('Profile'),
        actions: [
          if (headerProfile != null && headerIsMe != true)
            IconButton(
              onPressed: () =>
                  _openProfileDirectMessage(context, headerProfile),
              icon: const Icon(Icons.mail_outline_rounded),
              tooltip: 'Message',
            ),
          if (headerProfile != null && headerIsMe != true)
            _PublicProfileSafetyMenu(profile: headerProfile),
        ],
      ),
      body: NotificationListener<ScrollNotification>(
        onNotification: (notification) {
          if (notification.metrics.axis == Axis.vertical &&
              notification.metrics.extentAfter < 900 &&
              pages.canLoadMore) {
            unawaited(
              ref
                  .read(profilePostPaginationProvider(userId).notifier)
                  .loadMore(),
            );
          }
          return false;
        },
        child: FeedRefreshIndicator(
          onRefresh: () => _refreshProfile(ref),
          child: visibleBundle.when(
            skipLoadingOnReload: true,
            data: (data) {
              final allPosts = pages.initialized ? pages.posts : data.posts;
              final profile = _buildResolvedProfile(userId, seedProfile, data);
              final blockedUserIds = ref.watch(blockedUserIdsProvider);
              final profileIsBlocked = blockedUserIds.contains(userId);
              final userPosts = allPosts
                  .where((post) => post.userId == userId && !profileIsBlocked)
                  .toList();
              if (initialPostId != null) {
                userPosts.sort((a, b) {
                  if (a.id == initialPostId) return -1;
                  if (b.id == initialPostId) return 1;
                  return 0;
                });
              }
              final isMe = data.me.id == userId;
              final followedIds = ref.watch(followedUserIdsProvider);
              final followerIds = ref.watch(followerUserIdsProvider);
              final profileReposts = repostedItemsForProfile(
                posts: allPosts,
                profileUserId: userId,
                currentUserId: data.me.id,
                myRepostedPostIds: ref.watch(visibleRepostedPostIdsProvider),
                myRepostActivityTimes: ref.watch(
                  visibleRepostActivityTimesProvider,
                ),
              );
              final profileItems = [
                for (final item in profileReposts)
                  _PublicProfileFeedItem.repost(item),
                for (final post in userPosts) _PublicProfileFeedItem.post(post),
              ]..sort((a, b) => b.activityAt.compareTo(a.activityAt));
              final friends = _profileFriends(profile, data);
              final followers = _profileFollowers(
                profile,
                data,
                followedIds.contains(profile.userId),
                isMe ? followerIds : const {},
              );
              final spotsById = {for (final spot in data.spots) spot.id: spot};
              final itemIndexes = {
                for (var index = 0; index < profileItems.length; index++)
                  profileItems[index].key: index + 1,
              };
              final hasFooter =
                  pages.canLoadMore ||
                  pages.isLoadingMore ||
                  pages.error != null;

              // The old children list mounted lazily, but still constructed every
              // post configuration and repeatedly scanned all spots on rebuild.
              // Build only nearby rows and retain their identity after reorder.
              return ListView.builder(
                physics: const AlwaysScrollableScrollPhysics(),
                padding: const EdgeInsets.all(20),
                itemCount: 1 + profileItems.length + (hasFooter ? 1 : 0),
                findChildIndexCallback: (key) {
                  if (key == const ValueKey('public_profile_header')) return 0;
                  if (key == const ValueKey('profile_paging_footer')) {
                    return profileItems.length + 1;
                  }
                  return key is ValueKey<String>
                      ? itemIndexes[key.value]
                      : null;
                },
                itemBuilder: (context, index) {
                  if (index == 0) {
                    return Column(
                      key: const ValueKey('public_profile_header'),
                      crossAxisAlignment: CrossAxisAlignment.stretch,
                      children: [
                        _PublicProfileHero(
                          profile: profile,
                          postsCount:
                              pages.totalCount ??
                              userPosts.length + profileReposts.length,
                          friends: friends,
                          followers: followers,
                          isMe: isMe,
                          onPersonTap: (person) => _openProfileFromPublicPage(
                            context,
                            ref,
                            person,
                            data.me.id,
                          ),
                        ),
                        const SizedBox(height: 18),
                        if (profileIsBlocked)
                          const _BlockedProfileNotice()
                        else if (!isMe)
                          FollowButton(userId: profile.userId, expanded: true),
                        const SizedBox(height: 22),
                        Text(
                          'Posts',
                          style: Theme.of(context).textTheme.titleLarge,
                        ),
                        const SizedBox(height: 12),
                        if (profileItems.isEmpty) const _EmptyProfilePosts(),
                      ],
                    );
                  }
                  if (index == profileItems.length + 1) {
                    return PostPaginationFooter(
                      key: const ValueKey('profile_paging_footer'),
                      state: pages,
                      controller: ref.read(
                        profilePostPaginationProvider(userId).notifier,
                      ),
                    );
                  }
                  final item = profileItems[index - 1];
                  return Padding(
                    key: ValueKey(item.key),
                    padding: const EdgeInsets.only(bottom: 12),
                    child: TydesDesktopPostWidth(
                      child: _PublicProfilePostCard(
                        profile: item.repostHeader == null
                            ? profile
                            : _profileFromPost(item.post),
                        post: item.post,
                        spot: spotsById[item.post.spotId],
                        isMe: item.repostHeader == null
                            ? isMe
                            : data.me.id == item.post.userId,
                        repostHeader: item.repostHeader,
                      ),
                    ),
                  );
                },
              );
            },
            loading: () => ListView(
              physics: const AlwaysScrollableScrollPhysics(),
              padding: const EdgeInsets.all(20),
              children: const [
                SizedBox(
                  height: 280,
                  child: Center(child: CircularProgressIndicator()),
                ),
              ],
            ),
            error: (error, _) => ListView(
              physics: const AlwaysScrollableScrollPhysics(),
              padding: const EdgeInsets.all(20),
              children: [
                Text(friendlyLoadErrorMessage(error, label: 'profile')),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

enum _PublicProfileSafetyAction { report, block }

class _PublicProfileSafetyMenu extends ConsumerWidget {
  const _PublicProfileSafetyMenu({required this.profile});

  final PublicProfilePreview profile;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    return PopupMenuButton<_PublicProfileSafetyAction>(
      tooltip: 'Profile options',
      icon: const Icon(Icons.more_horiz_rounded),
      itemBuilder: (context) => const [
        PopupMenuItem(
          value: _PublicProfileSafetyAction.report,
          child: Text('Report profile'),
        ),
        PopupMenuItem(
          value: _PublicProfileSafetyAction.block,
          child: Text('Block surfer'),
        ),
      ],
      onSelected: (action) async {
        switch (action) {
          case _PublicProfileSafetyAction.report:
            await _reportProfile(context, ref, profile);
          case _PublicProfileSafetyAction.block:
            await _confirmAndBlockProfile(context, ref, profile);
        }
      },
    );
  }
}

Future<void> _reportProfile(
  BuildContext context,
  WidgetRef ref,
  PublicProfilePreview profile,
) async {
  try {
    await ref
        .read(surfRepositoryProvider)
        .reportSocialContent(
          targetType: 'profile',
          targetId: profile.userId,
          reason: 'Profile report',
        );
    if (!context.mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(
      const SnackBar(content: Text('Report sent. Thanks for helping TYDES.')),
    );
  } catch (_) {
    if (!context.mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(
      const SnackBar(content: Text('Could not report this profile right now.')),
    );
  }
}

Future<void> _confirmAndBlockProfile(
  BuildContext context,
  WidgetRef ref,
  PublicProfilePreview profile,
) async {
  final confirmed = await showDialog<bool>(
    context: context,
    builder: (context) => AlertDialog(
      title: Text('Block ${profile.displayName}?'),
      content: const Text(
        'You will not see their posts or profile in TYDES. You can undo this later from future safety settings.',
      ),
      actions: [
        TextButton(
          onPressed: () => Navigator.of(context).pop(false),
          child: const Text('Cancel'),
        ),
        FilledButton(
          onPressed: () => Navigator.of(context).pop(true),
          child: const Text('Block'),
        ),
      ],
    ),
  );
  if (confirmed != true || !context.mounted) return;
  if (!await blockSocialUser(ref, profile.userId)) return;
  ref.invalidate(_publicProfileBundleProvider);
  ref.invalidate(travelFeedPostsProvider);
  if (!context.mounted) return;
  ScaffoldMessenger.of(context).showSnackBar(
    SnackBar(
      content: Text('@${profile.handle ?? profile.displayName} blocked.'),
    ),
  );
  if (Navigator.of(context).canPop()) {
    Navigator.of(context).pop();
  }
}

class _BlockedProfileNotice extends StatelessWidget {
  const _BlockedProfileNotice();

  @override
  Widget build(BuildContext context) {
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(18),
        child: Row(
          children: [
            const Icon(Icons.block_rounded),
            const SizedBox(width: 12),
            Expanded(
              child: Text(
                'You blocked this surfer. Their posts are hidden from your feed.',
                style: Theme.of(context).textTheme.bodyMedium,
              ),
            ),
          ],
        ),
      ),
    );
  }
}

class _PublicProfileFeedItem {
  const _PublicProfileFeedItem({
    required this.post,
    required this.activityAt,
    required this.key,
    this.repostHeader,
  });

  factory _PublicProfileFeedItem.post(SocialPostModel post) =>
      _PublicProfileFeedItem(
        post: post,
        activityAt: _publicProfilePostCreatedAt(post),
        key: 'public_profile_post_${post.id}',
      );

  factory _PublicProfileFeedItem.repost(RepostedPostItem item) =>
      _PublicProfileFeedItem(
        post: item.post,
        activityAt: item.activityAt,
        key: 'public_profile_repost_${item.header}_${item.post.id}',
        repostHeader: item.header,
      );

  final SocialPostModel post;
  final DateTime activityAt;
  final String key;
  final String? repostHeader;
}

DateTime _publicProfilePostCreatedAt(SocialPostModel post) {
  return DateTime.tryParse(post.createdAt) ??
      DateTime.fromMillisecondsSinceEpoch(0);
}

class _PublicProfileHero extends StatelessWidget {
  const _PublicProfileHero({
    required this.profile,
    required this.postsCount,
    required this.friends,
    required this.followers,
    required this.isMe,
    required this.onPersonTap,
  });

  final PublicProfilePreview profile;
  final int postsCount;
  final List<ProfilePerson> friends;
  final List<ProfilePerson> followers;
  final bool isMe;
  final ValueChanged<PublicProfilePreview> onPersonTap;

  @override
  Widget build(BuildContext context) {
    return TydesProfileCover(
      coverUrl: profile.coverUrl,
      child: Padding(
        padding: const EdgeInsets.all(20),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Container(
                  padding: const EdgeInsets.all(3),
                  decoration: BoxDecoration(
                    shape: BoxShape.circle,
                    border: Border.all(color: Colors.white, width: 2),
                  ),
                  child: TydesProfileAvatar(
                    size: 68,
                    displayName: profile.displayName,
                    imageUrl: profile.avatarUrl,
                  ),
                ),
                const SizedBox(width: 18),
                Expanded(
                  child: Padding(
                    padding: const EdgeInsets.only(right: 56),
                    child: ProfileStatsRow(
                      children: [
                        _ProfileStat(
                          value: postsCount.toString(),
                          label: 'Posts',
                        ),
                        _ProfileStat(
                          value: friends.length.toString(),
                          label: 'Following',
                          onTap: () => showProfilePeopleSheet(
                            context: context,
                            title: 'Following',
                            people: friends,
                            onProfileTap: onPersonTap,
                            emptyText: 'Not following anyone yet.',
                          ),
                        ),
                        _ProfileStat(
                          value: followers.length.toString(),
                          label: 'Followers',
                          onTap: () => showProfilePeopleSheet(
                            context: context,
                            title: 'Followers',
                            people: followers,
                            onProfileTap: onPersonTap,
                            emptyText: 'No followers yet.',
                          ),
                        ),
                      ],
                    ),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 16),
            Row(
              children: [
                Flexible(
                  child: Text(
                    profile.displayName,
                    style: Theme.of(
                      context,
                    ).textTheme.headlineMedium?.copyWith(color: Colors.white),
                    overflow: TextOverflow.ellipsis,
                  ),
                ),
                if (profile.premium) ...[
                  const SizedBox(width: 8),
                  const Icon(Icons.verified_rounded, color: Color(0xFF8DE7DF)),
                ],
              ],
            ),
            const SizedBox(height: 6),
            Text(
              [
                if (profile.handle != null && profile.handle!.isNotEmpty)
                  '@${profile.handle}',
                profile.location ?? 'Bali',
                _skillLabel(profile.surfSkill),
              ].join(' • '),
              style: const TextStyle(color: Colors.white70),
            ),
            if ((profile.subtitle ?? '').trim().isNotEmpty) ...[
              const SizedBox(height: 12),
              Text(
                profile.subtitle!.trim(),
                style: const TextStyle(color: Colors.white),
              ),
            ],
          ],
        ),
      ),
    );
  }
}

class _ProfileStat extends StatelessWidget {
  const _ProfileStat({required this.value, required this.label, this.onTap});

  final String value;
  final String label;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    return InkWell(
      borderRadius: BorderRadius.circular(12),
      onTap: onTap,
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 2, vertical: 4),
        child: Column(
          children: [
            Text(
              value,
              style: const TextStyle(
                color: Colors.white,
                fontSize: 16,
                fontWeight: FontWeight.w900,
              ),
            ),
            Text(
              label,
              style: const TextStyle(color: Colors.white70, fontSize: 12),
            ),
          ],
        ),
      ),
    );
  }
}

String _skillLabel(String skill) {
  switch (skill) {
    case 'pro':
      return 'Pro';
    case 'intermediate':
      return 'Skilled';
    default:
      return 'Beginner';
  }
}

class _PublicProfilePostCard extends StatelessWidget {
  const _PublicProfilePostCard({
    required this.profile,
    required this.post,
    required this.spot,
    required this.isMe,
    this.repostHeader,
  });

  final PublicProfilePreview profile;
  final SocialPostModel post;
  final SpotModel? spot;
  final bool isMe;
  final String? repostHeader;

  @override
  Widget build(BuildContext context) {
    final isEvent = _isEventPost(post.postType);

    return Card(
      clipBehavior: Clip.antiAlias,
      child: Padding(
        padding: const EdgeInsets.all(18),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            if (repostHeader != null) ...[
              _PublicRepostHeader(label: repostHeader!),
              const SizedBox(height: 10),
            ],
            InkWell(
              key: ValueKey('profile-post-author-${post.id}'),
              borderRadius: BorderRadius.circular(12),
              onTap: repostHeader == null
                  ? null
                  : () => context.push(
                      '/profile/${Uri.encodeComponent(profile.userId)}',
                      extra: profile,
                    ),
              child: Row(
                children: [
                  TydesProfileAvatar(
                    size: 40,
                    displayName: profile.displayName,
                    imageUrl: profile.avatarUrl,
                  ),
                  const SizedBox(width: 12),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Row(
                          children: [
                            Flexible(
                              child: Text(
                                profile.displayName,
                                style: const TextStyle(
                                  fontWeight: FontWeight.w800,
                                ),
                                overflow: TextOverflow.ellipsis,
                              ),
                            ),
                            if (profile.premium) ...[
                              const SizedBox(width: 6),
                              const Icon(
                                Icons.verified_rounded,
                                size: 16,
                                color: Color(0xFF2AA7A1),
                              ),
                            ],
                          ],
                        ),
                        Text(
                          profile.handle == null || profile.handle!.isEmpty
                              ? '${post.visibility == 'followers' ? 'Followers' : 'Public'} ${isEvent ? 'event' : 'post'}'
                              : '@${profile.handle} • ${post.visibility == 'followers' ? 'Followers' : 'Public'} ${isEvent ? 'event' : 'post'}',
                        ),
                      ],
                    ),
                  ),
                ],
              ),
            ),
            if (spot != null) ...[
              const SizedBox(height: 10),
              ActionChip(
                avatar: const Icon(Icons.place_outlined, size: 16),
                label: Text(spot!.name),
                onPressed: () => context.push('/spot/${spot!.id}'),
              ),
            ],
            const SizedBox(height: 12),
            if (post.media.isNotEmpty) ...[
              SocialPostMediaCarousel(media: post.media),
              const SizedBox(height: 12),
            ],
            if (post.body.isNotEmpty) SocialPostBodyPreview(body: post.body),
            if (isEvent) ...[
              if (post.body.isNotEmpty) const SizedBox(height: 14),
              SurfInviteActions(post: post, spot: spot),
            ],
            const SizedBox(height: 12),
            PostEngagementBar(post: post, spot: spot),
          ],
        ),
      ),
    );
  }
}

class _PublicRepostHeader extends StatelessWidget {
  const _PublicRepostHeader({required this.label});

  final String label;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    return Row(
      children: [
        Icon(Icons.autorenew_rounded, size: 18, color: scheme.primary),
        const SizedBox(width: 6),
        Text(
          label,
          style: TextStyle(
            color: scheme.onSurfaceVariant,
            fontWeight: FontWeight.w800,
          ),
        ),
      ],
    );
  }
}

class _EmptyProfilePosts extends StatelessWidget {
  const _EmptyProfilePosts();

  @override
  Widget build(BuildContext context) {
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(18),
        child: Text(
          'No posts yet.',
          style: Theme.of(context).textTheme.bodyMedium,
        ),
      ),
    );
  }
}

class _PublicProfileBundle {
  const _PublicProfileBundle({
    required this.me,
    required this.friends,
    required this.posts,
    required this.spots,
    required this.socialProfiles,
  });

  final UserProfile me;
  final List<FriendProfileModel> friends;
  final List<SocialPostModel> posts;
  final List<SpotModel> spots;
  final List<SocialProfileModel> socialProfiles;
}

PublicProfilePreview _buildResolvedProfile(
  String userId,
  PublicProfilePreview? seed,
  _PublicProfileBundle data,
) {
  if (data.me.id == userId) {
    return PublicProfilePreview(
      userId: data.me.id,
      displayName: data.me.displayName,
      handle: data.me.handle,
      avatarUrl: data.me.avatarUrl,
      coverUrl: data.me.coverUrl,
      premium: data.me.premium,
      subtitle: data.me.bio,
      location: data.me.homeRegion,
      surfSkill: data.me.surfSkill,
    );
  }

  final friend = _friendForId(data.friends, userId);
  final post = _firstPostForUser(data.posts, userId);
  final socialProfile = _socialProfileForId(data.socialProfiles, userId);
  return PublicProfilePreview(
    userId: userId,
    displayName:
        seed?.displayName ??
        socialProfile?.displayName ??
        friend?.displayName ??
        post?.authorName ??
        'Surfer',
    handle:
        seed?.handle ??
        socialProfile?.handle ??
        post?.authorHandle ??
        _handleFromName(friend?.displayName),
    avatarUrl:
        seed?.avatarUrl ?? socialProfile?.avatarUrl ?? post?.authorAvatarUrl,
    coverUrl: seed?.coverUrl ?? socialProfile?.coverUrl,
    premium:
        seed?.premium ?? socialProfile?.premium ?? post?.authorPremium ?? false,
    // A present server profile is authoritative, including a cleared bio.
    // Route/friend previews may still contain the user's previous biography.
    subtitle: socialProfile != null
        ? socialProfile.subtitle?.trim() ?? ''
        : (seed?.subtitle ?? friend?.vibe)?.trim(),
    location:
        friend?.homeRegion ??
        seed?.location ??
        socialProfile?.location ??
        'Bali',
    surfSkill: seed?.surfSkill ?? socialProfile?.surfSkill ?? 'beginner',
  );
}

FriendProfileModel? _friendForId(List<FriendProfileModel> friends, String id) {
  for (final friend in friends) {
    if (friend.id == id) return friend;
  }
  return null;
}

SocialProfileModel? _socialProfileForId(
  List<SocialProfileModel> profiles,
  String id,
) {
  for (final profile in profiles) {
    if (profile.userId == id) return profile;
  }
  return null;
}

SocialPostModel? _firstPostForUser(List<SocialPostModel> posts, String id) {
  for (final post in posts) {
    if (post.userId == id) return post;
  }
  return null;
}

String? _handleFromName(String? name) {
  if (name == null || name.trim().isEmpty) return null;
  return name.toLowerCase().replaceAll(RegExp(r'[^a-z0-9]+'), '');
}

String _displayNameFromUserId(String userId) {
  final cleaned = userId
      .replaceFirst(RegExp(r'^(usr|friend|sample|follower)_'), '')
      .replaceAll(RegExp(r'[^a-z0-9]+', caseSensitive: false), ' ')
      .trim();
  if (cleaned.isEmpty) return 'TYDES Surfer';
  return cleaned
      .split(RegExp(r'\s+'))
      .map(
        (word) => word.isEmpty
            ? word
            : '${word[0].toUpperCase()}${word.substring(1)}',
      )
      .join(' ');
}

bool _isEventPost(String postType) {
  return postType == 'surf_plan' || postType == 'looking_for_buddy';
}

PublicProfilePreview _profileFromPost(SocialPostModel post) {
  return PublicProfilePreview(
    userId: post.userId,
    displayName: post.authorName,
    handle: post.authorHandle,
    avatarUrl: post.authorAvatarUrl,
    premium: post.authorPremium,
  );
}

void _openProfileDirectMessage(
  BuildContext context,
  PublicProfilePreview profile,
) {
  final threadId = (profile.handle?.trim().isNotEmpty ?? false)
      ? profile.handle!.trim()
      : profile.userId;
  context.push('/messages?thread=$threadId', extra: profile);
}

List<ProfilePerson> _profileFriends(
  PublicProfilePreview profile,
  _PublicProfileBundle data,
) {
  final people = <ProfilePerson>[];
  for (final friend in data.friends) {
    if (friend.id == profile.userId) continue;
    people.add(
      ProfilePerson(
        profile: _previewFromFriend(friend),
        subtitle: friend.homeRegion,
        canFollow: friend.id != data.me.id,
      ),
    );
  }
  if (profile.userId != data.me.id) {
    people.insert(
      0,
      ProfilePerson(
        profile: PublicProfilePreview(
          userId: data.me.id,
          displayName: data.me.displayName,
          handle: data.me.handle,
          avatarUrl: data.me.avatarUrl,
          coverUrl: data.me.coverUrl,
          premium: data.me.premium,
          subtitle: data.me.bio,
        ),
        subtitle: 'Mutual friend',
        canFollow: false,
      ),
    );
  }
  return people;
}

List<ProfilePerson> _profileFollowers(
  PublicProfilePreview profile,
  _PublicProfileBundle data,
  bool followedByViewer,
  Set<String> followerUserIds,
) {
  final followers = <ProfilePerson>[..._sampleFollowers(profile)];
  if (followedByViewer && profile.userId != data.me.id) {
    followers.insert(
      0,
      ProfilePerson(
        profile: PublicProfilePreview(
          userId: data.me.id,
          displayName: data.me.displayName,
          handle: data.me.handle,
          avatarUrl: data.me.avatarUrl,
          coverUrl: data.me.coverUrl,
          premium: data.me.premium,
          subtitle: data.me.bio,
        ),
        subtitle: 'Following',
        canFollow: false,
      ),
    );
  }
  if (profile.userId == data.me.id) {
    final existingIds = followers
        .map((person) => person.profile.userId)
        .toSet();
    for (final userId in followerUserIds) {
      if (existingIds.contains(userId)) continue;
      followers.add(
        ProfilePerson(
          profile: _profileForUserId(userId, data),
          subtitle: 'Follower',
          forceFollowerActions: true,
        ),
      );
    }
  }
  return followers;
}

List<ProfilePerson> _sampleFollowers(PublicProfilePreview profile) {
  return const [];
}

PublicProfilePreview _profileForUserId(
  String userId,
  _PublicProfileBundle data,
) {
  if (userId == data.me.id) {
    return PublicProfilePreview(
      userId: data.me.id,
      displayName: data.me.displayName,
      handle: data.me.handle,
      avatarUrl: data.me.avatarUrl,
      coverUrl: data.me.coverUrl,
      premium: data.me.premium,
      subtitle: data.me.bio,
      location: data.me.homeRegion,
      surfSkill: data.me.surfSkill,
    );
  }
  final friend = _friendForId(data.friends, userId);
  if (friend != null) return _previewFromFriend(friend);
  return PublicProfilePreview(
    userId: userId,
    displayName: _displayNameFromUserId(userId),
    handle: _handleFromName(userId),
  );
}

PublicProfilePreview _previewFromFriend(FriendProfileModel friend) {
  return PublicProfilePreview(
    userId: friend.id,
    displayName: friend.displayName,
    handle: _handleFromName(friend.displayName),
    subtitle: friend.vibe,
  );
}

void _openProfileFromPublicPage(
  BuildContext context,
  WidgetRef ref,
  PublicProfilePreview profile,
  String currentUserId,
) {
  if (profile.userId == currentUserId) {
    ref.read(currentTabProvider.notifier).state = 4;
    context.go('/');
    return;
  }
  context.push('/profile/${profile.userId}', extra: profile);
}
