import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../app/main_map_navigation.dart';
import '../../core/network/api_error_message.dart';
import '../../core/network/api_models.dart';
import '../../core/network/spot_catalog_provider.dart';
import '../../core/network/surf_repository.dart';
import '../home/home_page.dart';
import 'favorite_spot_action.dart';

const _favoriteAccent = Color(0xFF2AA7A1);

final spotsProvider = spotCatalogProvider;

final spotForecastsBySpotProvider =
    FutureProvider.autoDispose<Map<String, ForecastModel>>((ref) async {
      final forecasts = await ref
          .watch(surfRepositoryProvider)
          .fetchForecasts();
      final firstForecastBySpot = <String, ForecastModel>{};
      for (final forecast in forecasts) {
        firstForecastBySpot.putIfAbsent(forecast.spotId, () => forecast);
      }
      return firstForecastBySpot;
    });

final spotCardForecastProvider = FutureProvider.autoDispose
    .family<ForecastModel?, String>((ref, spotId) async {
      final forecasts = await ref
          .watch(surfRepositoryProvider)
          .fetchForecasts(spotId: spotId);
      if (forecasts.isEmpty) return null;
      return forecasts.first;
    });

const _groupByRegionThreshold = 5;
const _groupWithinRegionThreshold = 8;
const _baliAreaOrder = <String>[
  'Canggu',
  'Bukit / Uluwatu',
  'Kuta / Airport Reefs',
  'Sanur',
  'Keramas / East Bali',
  'Medewi / West Bali',
  'Nusa Lembongan',
];

class SpotsPage extends ConsumerStatefulWidget {
  const SpotsPage({super.key});

  @override
  ConsumerState<SpotsPage> createState() => _SpotsPageState();
}

class _SpotsPageState extends ConsumerState<SpotsPage> {
  final _searchController = TextEditingController();
  bool _changingFreeLiveSpot = false;

  String get _searchQuery => _searchController.text.trim();

  @override
  void dispose() {
    _searchController.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final spots = ref.watch(spotsProvider);
    final favoriteSpotIds = ref.watch(favoriteSpotIdsProvider);
    final ads = ref.watch(homeAdsProvider);
    final me = ref.watch(meProvider);
    final isPremium = me.maybeWhen(
      data: (profile) => profile.premium,
      orElse: () => false,
    );

    return Scaffold(
      appBar: AppBar(
        title: const Text('Surf spots'),
        actions: [
          IconButton(
            onPressed: () => openMainSpotsMap(context, ref),
            icon: const Icon(Icons.map_outlined),
            tooltip: 'Map view',
          ),
        ],
      ),
      body: Padding(
        padding: const EdgeInsets.all(20),
        child: spots.when(
          data: (items) {
            if (items.isEmpty) {
              return const _EmptySpotsState();
            }

            final filteredItems = _searchQuery.isEmpty
                ? items
                : _sortSpots(
                    items
                        .where((spot) => _matchesSpot(spot, _searchQuery))
                        .toList(),
                  );
            final favoriteSpots = _sortSpots(
              items.where((spot) => favoriteSpotIds.contains(spot.id)).toList(),
            );
            final profile = me.valueOrNull;
            final freeLiveSpotId = me.valueOrNull?.freeLiveSpotId;
            final premiumBreak = profile?.premium == false
                ? _spotById(items, freeLiveSpotId)
                : null;

            final countries = _groupBy(filteredItems, (spot) => spot.country);
            final orderedCountryNames = _orderedGroupedKeys(countries);

            return ListView(
              children: [
                const _SpotsHero(),
                const SizedBox(height: 18),
                _SpotsSearchBar(
                  controller: _searchController,
                  onChanged: (_) => setState(() {}),
                  onCleared: () {
                    _searchController.clear();
                    setState(() {});
                  },
                ),
                const SizedBox(height: 18),
                if (_searchQuery.isEmpty && premiumBreak != null) ...[
                  _PremiumBreakCard(
                    spot: premiumBreak,
                    profile: profile!,
                    isChanging: _changingFreeLiveSpot,
                    onChange: () =>
                        _openFreeLiveSpotPicker(items, premiumBreak),
                  ),
                  const SizedBox(height: 18),
                ],
                if (_searchQuery.isEmpty) ...[
                  _FavoritesSection(
                    spots: favoriteSpots,
                    isPremium: isPremium,
                    favoriteSpotIds: favoriteSpotIds,
                    onFavoritePressed: (spotId) =>
                        toggleFavoriteSpot(context, ref, spotId),
                  ),
                  const SizedBox(height: 18),
                ],
                Row(
                  children: [
                    Expanded(
                      child: Text(
                        _searchQuery.isEmpty
                            ? 'Countries'
                            : 'Search results (${filteredItems.length})',
                        style: Theme.of(context).textTheme.titleLarge,
                      ),
                    ),
                    FilledButton.tonalIcon(
                      onPressed: () => openMainSpotsMap(context, ref),
                      icon: const Icon(Icons.public),
                      label: const Text('Map'),
                    ),
                  ],
                ),
                const SizedBox(height: 10),
                if (filteredItems.isEmpty)
                  const Card(
                    child: Padding(
                      padding: EdgeInsets.all(18),
                      child: Text(
                        'No spots matched that search yet. Try a country, area, or break name.',
                      ),
                    ),
                  )
                else
                  ...orderedCountryNames.map(
                    (country) => Padding(
                      padding: const EdgeInsets.only(bottom: 12),
                      child: _CountrySection(
                        country: country,
                        spots: _sortSpots(countries[country]!),
                        isPremium: isPremium,
                        favoriteSpotIds: favoriteSpotIds,
                        onFavoritePressed: (spotId) =>
                            toggleFavoriteSpot(context, ref, spotId),
                      ),
                    ),
                  ),
                const SizedBox(height: 8),
                _PartnerOffers(ads: ads),
              ],
            );
          },
          loading: () => const Center(child: CircularProgressIndicator()),
          error: (error, _) => Center(
            child: Text(friendlyLoadErrorMessage(error, label: 'spots')),
          ),
        ),
      ),
    );
  }

  List<SpotModel> _sortSpots(List<SpotModel> spots) {
    final next = [...spots];
    next.sort((a, b) {
      final country = a.country.compareTo(b.country);
      if (country != 0) return country;
      final region = a.region.compareTo(b.region);
      if (region != 0) return region;
      final area = a.area.compareTo(b.area);
      if (area != 0) return area;
      return a.name.compareTo(b.name);
    });
    return next;
  }

  Map<String, List<SpotModel>> _groupBy(
    List<SpotModel> spots,
    String Function(SpotModel spot) keyOf,
  ) {
    final groups = <String, List<SpotModel>>{};
    for (final spot in spots) {
      groups.putIfAbsent(keyOf(spot), () => []).add(spot);
    }
    return groups;
  }

  bool _matchesSpot(SpotModel spot, String query) {
    final q = query.toLowerCase();
    return spot.name.toLowerCase().contains(q) ||
        spot.area.toLowerCase().contains(q) ||
        spot.region.toLowerCase().contains(q) ||
        spot.country.toLowerCase().contains(q);
  }

  SpotModel? _spotById(List<SpotModel> spots, String? spotId) {
    if (spotId == null || spotId.isEmpty) return null;
    for (final spot in spots) {
      if (spot.id == spotId) return spot;
    }
    return null;
  }

  Future<void> _openFreeLiveSpotPicker(
    List<SpotModel> spots,
    SpotModel currentSpot,
  ) async {
    final profile = ref.read(meProvider).valueOrNull;
    if (profile == null) return;
    final remaining = profile.freeLiveSpotChangeRemaining(DateTime.now());
    if (remaining != null) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(
            'You can change your premium break again in ${_friendlyCooldown(remaining)}.',
          ),
        ),
      );
      return;
    }

    final selected = await showModalBottomSheet<SpotModel>(
      context: context,
      isScrollControlled: true,
      showDragHandle: true,
      builder: (context) => _FreeLiveSpotPickerSheet(
        spots: spots,
        selectedSpotId: currentSpot.id,
      ),
    );
    if (!mounted || selected == null || selected.id == currentSpot.id) return;

    final messenger = ScaffoldMessenger.of(context);
    setState(() => _changingFreeLiveSpot = true);
    try {
      await ref.read(surfRepositoryProvider).setFreeLiveSpot(selected.id);
      ref.invalidate(meProvider);
      ref.invalidate(dashboardProvider);
      ref.invalidate(spotForecastsBySpotProvider);
      ref.invalidate(spotCardForecastProvider(currentSpot.id));
      ref.invalidate(spotCardForecastProvider(selected.id));
      if (!mounted) return;
      messenger.showSnackBar(
        SnackBar(content: Text('Premium break changed to ${selected.name}.')),
      );
    } catch (error) {
      if (!mounted) return;
      messenger.showSnackBar(
        SnackBar(
          content: Text(error.toString().replaceFirst('Bad state: ', '')),
        ),
      );
    } finally {
      if (mounted) {
        setState(() => _changingFreeLiveSpot = false);
      }
    }
  }
}

List<String> _orderedGroupedKeys(Map<String, List<SpotModel>> groups) {
  final next = groups.keys.toList();
  next.sort((a, b) {
    final countCompare = groups[b]!.length.compareTo(groups[a]!.length);
    if (countCompare != 0) return countCompare;
    return a.compareTo(b);
  });
  return next;
}

bool _pickerMatchesSpot(SpotModel spot, String query) {
  return spot.name.toLowerCase().contains(query) ||
      spot.area.toLowerCase().contains(query) ||
      spot.region.toLowerCase().contains(query) ||
      spot.country.toLowerCase().contains(query);
}

String _friendlyCooldown(Duration duration) {
  final totalMinutes = duration.inMinutes <= 0 ? 1 : duration.inMinutes;
  final hours = totalMinutes ~/ 60;
  final minutes = totalMinutes % 60;
  if (hours <= 0) return '${minutes}m';
  if (minutes <= 0) return '${hours}h';
  return '${hours}h ${minutes}m';
}

class _SpotsSearchBar extends StatelessWidget {
  const _SpotsSearchBar({
    required this.controller,
    required this.onChanged,
    required this.onCleared,
  });

  final TextEditingController controller;
  final ValueChanged<String> onChanged;
  final VoidCallback onCleared;

  @override
  Widget build(BuildContext context) {
    return TextField(
      controller: controller,
      onChanged: onChanged,
      textInputAction: TextInputAction.search,
      decoration: InputDecoration(
        hintText: 'Search spots, areas, or countries',
        prefixIcon: const Icon(Icons.search),
        suffixIcon: controller.text.isEmpty
            ? null
            : IconButton(onPressed: onCleared, icon: const Icon(Icons.close)),
        filled: true,
        fillColor: Theme.of(context).cardColor,
        border: OutlineInputBorder(
          borderRadius: BorderRadius.circular(20),
          borderSide: BorderSide.none,
        ),
        contentPadding: const EdgeInsets.symmetric(
          horizontal: 18,
          vertical: 16,
        ),
      ),
    );
  }
}

class _SpotsHero extends ConsumerWidget {
  const _SpotsHero();

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    return Container(
      padding: const EdgeInsets.all(22),
      decoration: BoxDecoration(
        gradient: const LinearGradient(
          colors: [Color(0xFF064D63), Color(0xFF0AAFB3), Color(0xFFE9B872)],
          begin: Alignment.topLeft,
          end: Alignment.bottomRight,
        ),
        borderRadius: BorderRadius.circular(30),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Icon(Icons.waves, color: Colors.white, size: 34),
          const SizedBox(height: 28),
          Text(
            'Find your next paddle out',
            style: Theme.of(
              context,
            ).textTheme.headlineMedium?.copyWith(color: Colors.white),
          ),
          const SizedBox(height: 8),
          const Text(
            'Favorites, live forecast cards, map view, and country surf guides now live here.',
            style: TextStyle(color: Colors.white70),
          ),
          const SizedBox(height: 16),
          FilledButton.tonalIcon(
            onPressed: () => openMainSpotsMap(context, ref),
            icon: const Icon(Icons.map_outlined),
            label: const Text('Open map'),
          ),
        ],
      ),
    );
  }
}

class _PartnerOffers extends StatelessWidget {
  const _PartnerOffers({required this.ads});

  final AsyncValue<List<AdModel>> ads;

  @override
  Widget build(BuildContext context) {
    return ads.when(
      data: (items) {
        if (items.isEmpty) return const SizedBox.shrink();
        return Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              'Partner offers',
              style: Theme.of(context).textTheme.titleLarge,
            ),
            const SizedBox(height: 10),
            ...items.map(
              (ad) => Card(
                child: ListTile(
                  contentPadding: const EdgeInsets.all(16),
                  title: Text(ad.title),
                  subtitle: Text(ad.partner),
                  trailing: Text(ad.cta),
                ),
              ),
            ),
          ],
        );
      },
      loading: () => const SizedBox.shrink(),
      error: (_, _) => const SizedBox.shrink(),
    );
  }
}

class _PremiumBreakCard extends StatelessWidget {
  const _PremiumBreakCard({
    required this.spot,
    required this.profile,
    required this.isChanging,
    required this.onChange,
  });

  final SpotModel spot;
  final UserProfile profile;
  final bool isChanging;
  final VoidCallback onChange;

  @override
  Widget build(BuildContext context) {
    final remaining = profile.freeLiveSpotChangeRemaining(DateTime.now());
    final theme = Theme.of(context);
    final dark = theme.brightness == Brightness.dark;
    final canChange = remaining == null && !isChanging;
    final buttonLabel = remaining == null
        ? 'Change'
        : _friendlyCooldown(remaining);

    return Card(
      color: dark
          ? theme.colorScheme.primaryContainer
          : const Color(0xFFE8FAF8),
      child: InkWell(
        borderRadius: BorderRadius.circular(24),
        onTap: () => context.push('/spot/${spot.id}'),
        child: Padding(
          padding: const EdgeInsets.all(16),
          child: Row(
            children: [
              Container(
                width: 46,
                height: 46,
                decoration: BoxDecoration(
                  gradient: const LinearGradient(
                    colors: [Color(0xFF009DA3), Color(0xFF78D7C7)],
                    begin: Alignment.topLeft,
                    end: Alignment.bottomRight,
                  ),
                  borderRadius: BorderRadius.circular(16),
                ),
                child: const Icon(Icons.lock_open_rounded, color: Colors.white),
              ),
              const SizedBox(width: 14),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Row(
                      children: [
                        Container(
                          padding: const EdgeInsets.symmetric(
                            horizontal: 10,
                            vertical: 5,
                          ),
                          decoration: BoxDecoration(
                            color: theme.cardColor,
                            borderRadius: BorderRadius.circular(99),
                          ),
                          child: Text(
                            'Premium break',
                            style: Theme.of(context).textTheme.labelMedium
                                ?.copyWith(
                                  color: dark
                                      ? theme.colorScheme.primary
                                      : const Color(0xFF007A80),
                                  fontWeight: FontWeight.w900,
                                ),
                          ),
                        ),
                      ],
                    ),
                    const SizedBox(height: 8),
                    Row(
                      children: [
                        Expanded(
                          child: Text(
                            spot.name,
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                            style: Theme.of(context).textTheme.titleMedium
                                ?.copyWith(fontWeight: FontWeight.w900),
                          ),
                        ),
                        const SizedBox(width: 8),
                        OutlinedButton(
                          onPressed: canChange ? onChange : null,
                          style: OutlinedButton.styleFrom(
                            minimumSize: const Size(0, 32),
                            padding: const EdgeInsets.symmetric(
                              horizontal: 12,
                              vertical: 8,
                            ),
                          ),
                          child: isChanging
                              ? const SizedBox(
                                  width: 14,
                                  height: 14,
                                  child: CircularProgressIndicator(
                                    strokeWidth: 2,
                                  ),
                                )
                              : Text(buttonLabel),
                        ),
                      ],
                    ),
                    if (remaining != null) ...[
                      const SizedBox(height: 4),
                      Text(
                        'You can change it again in ${_friendlyCooldown(remaining)}.',
                        style: Theme.of(context).textTheme.bodySmall?.copyWith(
                          color: dark
                              ? theme.colorScheme.onSurfaceVariant
                              : const Color(0xFF516163),
                          fontWeight: FontWeight.w700,
                        ),
                      ),
                    ],
                    const SizedBox(height: 2),
                    Text(
                      '${spot.area}, ${spot.region}',
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: Theme.of(context).textTheme.bodySmall?.copyWith(
                        color: dark
                            ? theme.colorScheme.onSurfaceVariant
                            : const Color(0xFF516163),
                      ),
                    ),
                  ],
                ),
              ),
              const SizedBox(width: 10),
              const Icon(Icons.chevron_right_rounded),
            ],
          ),
        ),
      ),
    );
  }
}

class _FreeLiveSpotPickerSheet extends StatefulWidget {
  const _FreeLiveSpotPickerSheet({
    required this.spots,
    required this.selectedSpotId,
  });

  final List<SpotModel> spots;
  final String selectedSpotId;

  @override
  State<_FreeLiveSpotPickerSheet> createState() =>
      _FreeLiveSpotPickerSheetState();
}

class _FreeLiveSpotPickerSheetState extends State<_FreeLiveSpotPickerSheet> {
  final _controller = TextEditingController();
  String _query = '';

  @override
  void dispose() {
    _controller.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final query = _query.trim().toLowerCase();
    final spots = [...widget.spots]
      ..sort((a, b) {
        final country = a.country.compareTo(b.country);
        if (country != 0) return country;
        final region = a.region.compareTo(b.region);
        if (region != 0) return region;
        final area = a.area.compareTo(b.area);
        if (area != 0) return area;
        return a.name.compareTo(b.name);
      });
    final filtered = query.isEmpty
        ? spots.take(80).toList()
        : spots
              .where((spot) => _pickerMatchesSpot(spot, query))
              .take(80)
              .toList();

    return SafeArea(
      child: SizedBox(
        height: MediaQuery.sizeOf(context).height * 0.78,
        child: ListView(
          padding: const EdgeInsets.fromLTRB(18, 0, 18, 24),
          children: [
            Text(
              'Change premium break',
              style: Theme.of(context).textTheme.titleLarge,
            ),
            const SizedBox(height: 6),
            Text(
              'Free users can keep one live-data spot active. After changing, it locks for 24 hours.',
              style: Theme.of(context).textTheme.bodyMedium,
            ),
            const SizedBox(height: 14),
            TextField(
              controller: _controller,
              autofocus: true,
              onChanged: (value) => setState(() => _query = value),
              decoration: InputDecoration(
                hintText: 'Search spots',
                prefixIcon: const Icon(Icons.search),
                suffixIcon: _query.isEmpty
                    ? null
                    : IconButton(
                        onPressed: () {
                          _controller.clear();
                          setState(() => _query = '');
                        },
                        icon: const Icon(Icons.close),
                      ),
              ),
            ),
            const SizedBox(height: 12),
            if (filtered.isEmpty)
              const Card(
                child: Padding(
                  padding: EdgeInsets.all(16),
                  child: Text('No matching breaks found.'),
                ),
              )
            else
              ...filtered.map(
                (spot) => Card(
                  child: ListTile(
                    leading: Icon(
                      spot.id == widget.selectedSpotId
                          ? Icons.check_circle
                          : Icons.waves,
                      color: spot.id == widget.selectedSpotId
                          ? _favoriteAccent
                          : null,
                    ),
                    title: Text(spot.name),
                    subtitle: Text('${spot.area}, ${spot.region}'),
                    trailing: spot.id == widget.selectedSpotId
                        ? const Text('Current')
                        : const Icon(Icons.chevron_right),
                    onTap: () => Navigator.of(context).pop(spot),
                  ),
                ),
              ),
          ],
        ),
      ),
    );
  }
}

class _FavoritesSection extends StatelessWidget {
  const _FavoritesSection({
    required this.spots,
    required this.isPremium,
    required this.favoriteSpotIds,
    required this.onFavoritePressed,
  });

  final List<SpotModel> spots;
  final bool isPremium;
  final Set<String> favoriteSpotIds;
  final ValueChanged<String> onFavoritePressed;

  @override
  Widget build(BuildContext context) {
    if (spots.isEmpty) {
      return Card(
        child: Padding(
          padding: const EdgeInsets.all(18),
          child: Row(
            children: [
              const Icon(Icons.favorite_border),
              const SizedBox(width: 12),
              Expanded(
                child: Text(
                  'Favorites will show here once you save a few breaks.',
                  style: Theme.of(context).textTheme.bodyMedium,
                ),
              ),
            ],
          ),
        ),
      );
    }

    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text('Favorites', style: Theme.of(context).textTheme.titleLarge),
        const SizedBox(height: 10),
        ...spots.map(
          (spot) => Padding(
            padding: const EdgeInsets.only(bottom: 12),
            child: _SpotCard(
              spot: spot,
              isPremium: isPremium,
              isFavorite: favoriteSpotIds.contains(spot.id),
              onFavoritePressed: () => onFavoritePressed(spot.id),
            ),
          ),
        ),
      ],
    );
  }
}

class _CountrySection extends StatelessWidget {
  const _CountrySection({
    required this.country,
    required this.spots,
    required this.isPremium,
    required this.favoriteSpotIds,
    required this.onFavoritePressed,
  });

  final String country;
  final List<SpotModel> spots;
  final bool isPremium;
  final Set<String> favoriteSpotIds;
  final ValueChanged<String> onFavoritePressed;

  @override
  Widget build(BuildContext context) {
    final shouldGroupByRegion = spots.length > _groupByRegionThreshold;

    return Card(
      clipBehavior: Clip.antiAlias,
      child: ExpansionTile(
        key: PageStorageKey('spots-country-$country'),
        tilePadding: const EdgeInsets.symmetric(horizontal: 18, vertical: 4),
        childrenPadding: const EdgeInsets.fromLTRB(12, 0, 12, 12),
        title: Text(country, style: Theme.of(context).textTheme.titleMedium),
        subtitle: Text(
          shouldGroupByRegion
              ? '${spots.length} breaks grouped by area'
              : '${spots.length} beach${spots.length == 1 ? '' : 'es'}',
        ),
        children: shouldGroupByRegion
            ? _regionSections()
            : _spotCards(spots, includeCountry: false),
      ),
    );
  }

  List<Widget> _regionSections() {
    final regions = <String, List<SpotModel>>{};
    for (final spot in spots) {
      regions.putIfAbsent(spot.region, () => []).add(spot);
    }

    final regionNames = _orderedGroupedKeys(regions);
    return regionNames
        .map(
          (region) => _RegionSection(
            region: region,
            spots: regions[region]!,
            isPremium: isPremium,
            favoriteSpotIds: favoriteSpotIds,
            onFavoritePressed: onFavoritePressed,
          ),
        )
        .toList();
  }

  List<Widget> _spotCards(
    List<SpotModel> items, {
    required bool includeCountry,
  }) {
    return items
        .map(
          (spot) => Padding(
            padding: const EdgeInsets.only(bottom: 10),
            child: _SpotCard(
              spot: spot,
              isPremium: isPremium,
              includeCountry: includeCountry,
              isFavorite: favoriteSpotIds.contains(spot.id),
              onFavoritePressed: () => onFavoritePressed(spot.id),
            ),
          ),
        )
        .toList();
  }
}

class _RegionSection extends StatelessWidget {
  const _RegionSection({
    required this.region,
    required this.spots,
    required this.isPremium,
    required this.favoriteSpotIds,
    required this.onFavoritePressed,
  });

  final String region;
  final List<SpotModel> spots;
  final bool isPremium;
  final Set<String> favoriteSpotIds;
  final ValueChanged<String> onFavoritePressed;

  @override
  Widget build(BuildContext context) {
    if (region == 'Bali') {
      return _BaliRegionSection(
        spots: spots,
        isPremium: isPremium,
        favoriteSpotIds: favoriteSpotIds,
        onFavoritePressed: onFavoritePressed,
      );
    }

    final areaGroups = <String, List<SpotModel>>{};
    for (final spot in spots) {
      areaGroups.putIfAbsent(spot.area, () => []).add(spot);
    }
    final areas = _orderedGroupedKeys(areaGroups);
    final shouldGroupByArea =
        spots.length >= _groupWithinRegionThreshold && areas.length >= 3;

    return Padding(
      padding: const EdgeInsets.only(bottom: 10),
      child: DecoratedBox(
        decoration: BoxDecoration(
          color: Theme.of(context).brightness == Brightness.dark
              ? Theme.of(context).colorScheme.surfaceContainerLow
              : const Color(0xFFF6F3ED),
          borderRadius: BorderRadius.circular(18),
        ),
        child: ExpansionTile(
          key: PageStorageKey('spots-region-${spots.first.country}-$region'),
          tilePadding: const EdgeInsets.symmetric(horizontal: 16),
          childrenPadding: const EdgeInsets.fromLTRB(10, 0, 10, 10),
          title: Text(region),
          subtitle: Text('${spots.length} breaks • ${areas.join(', ')}'),
          children: shouldGroupByArea ? _areaSections() : _spotCards(),
        ),
      ),
    );
  }

  List<Widget> _areaSections() {
    final groups = <String, List<SpotModel>>{};
    for (final spot in spots) {
      groups.putIfAbsent(spot.area, () => []).add(spot);
    }

    final orderedAreas = _orderedGroupedKeys(groups);
    return orderedAreas
        .map(
          (area) => Padding(
            padding: const EdgeInsets.only(bottom: 10),
            child: _AreaSection(
              label: area,
              spots: groups[area]!,
              isPremium: isPremium,
              favoriteSpotIds: favoriteSpotIds,
              onFavoritePressed: onFavoritePressed,
            ),
          ),
        )
        .toList();
  }

  List<Widget> _spotCards() {
    return spots
        .map(
          (spot) => Padding(
            padding: const EdgeInsets.only(bottom: 10),
            child: _SpotCard(
              spot: spot,
              isPremium: isPremium,
              includeCountry: false,
              isFavorite: favoriteSpotIds.contains(spot.id),
              onFavoritePressed: () => onFavoritePressed(spot.id),
            ),
          ),
        )
        .toList();
  }
}

class _BaliRegionSection extends StatelessWidget {
  const _BaliRegionSection({
    required this.spots,
    required this.isPremium,
    required this.favoriteSpotIds,
    required this.onFavoritePressed,
  });

  final List<SpotModel> spots;
  final bool isPremium;
  final Set<String> favoriteSpotIds;
  final ValueChanged<String> onFavoritePressed;

  @override
  Widget build(BuildContext context) {
    final groups = <String, List<SpotModel>>{};
    for (final spot in spots) {
      final key = _baliAreaForSpot(spot);
      groups.putIfAbsent(key, () => []).add(spot);
    }

    final orderedAreas = groups.keys.toList()
      ..sort((a, b) {
        final countCompare = groups[b]!.length.compareTo(groups[a]!.length);
        if (countCompare != 0) return countCompare;
        final aIndex = _baliAreaOrder.indexOf(a);
        final bIndex = _baliAreaOrder.indexOf(b);
        if (aIndex != -1 && bIndex != -1) return aIndex.compareTo(bIndex);
        if (aIndex != -1) return -1;
        if (bIndex != -1) return 1;
        return a.compareTo(b);
      });

    return Padding(
      padding: const EdgeInsets.only(bottom: 10),
      child: DecoratedBox(
        decoration: BoxDecoration(
          color: Theme.of(context).brightness == Brightness.dark
              ? Theme.of(context).colorScheme.surfaceContainerLow
              : const Color(0xFFF6F3ED),
          borderRadius: BorderRadius.circular(18),
        ),
        child: ExpansionTile(
          key: const PageStorageKey('spots-region-Indonesia-Bali'),
          tilePadding: const EdgeInsets.symmetric(horizontal: 16),
          childrenPadding: const EdgeInsets.fromLTRB(10, 0, 10, 10),
          title: const Text('Bali'),
          subtitle: Text(
            '${spots.length} breaks • ${orderedAreas.length} surf areas',
          ),
          children: orderedAreas
              .map(
                (area) => Padding(
                  padding: const EdgeInsets.only(bottom: 10),
                  child: _AreaSection(
                    label: area,
                    spots: groups[area]!,
                    isPremium: isPremium,
                    favoriteSpotIds: favoriteSpotIds,
                    onFavoritePressed: onFavoritePressed,
                  ),
                ),
              )
              .toList(),
        ),
      ),
    );
  }
}

class _AreaSection extends StatelessWidget {
  const _AreaSection({
    required this.label,
    required this.spots,
    required this.isPremium,
    required this.favoriteSpotIds,
    required this.onFavoritePressed,
  });

  final String label;
  final List<SpotModel> spots;
  final bool isPremium;
  final Set<String> favoriteSpotIds;
  final ValueChanged<String> onFavoritePressed;

  @override
  Widget build(BuildContext context) {
    final sorted = [...spots]..sort((a, b) => a.name.compareTo(b.name));
    final preview = sorted.take(3).map((spot) => spot.name).join(', ');

    return DecoratedBox(
      decoration: BoxDecoration(
        color: Theme.of(context).cardColor,
        borderRadius: BorderRadius.circular(16),
      ),
      child: ExpansionTile(
        key: PageStorageKey(
          'spots-area-${spots.first.country}-${spots.first.region}-$label',
        ),
        tilePadding: const EdgeInsets.symmetric(horizontal: 16),
        childrenPadding: const EdgeInsets.fromLTRB(10, 0, 10, 10),
        title: Text(label),
        subtitle: Text('${sorted.length} breaks • $preview'),
        children: sorted
            .map(
              (spot) => Padding(
                padding: const EdgeInsets.only(bottom: 10),
                child: _SpotCard(
                  spot: spot,
                  isPremium: isPremium,
                  includeCountry: false,
                  isFavorite: favoriteSpotIds.contains(spot.id),
                  onFavoritePressed: () => onFavoritePressed(spot.id),
                ),
              ),
            )
            .toList(),
      ),
    );
  }
}

String _baliAreaForSpot(SpotModel spot) {
  switch (spot.area) {
    case 'Canggu':
      return 'Canggu';
    case 'Uluwatu':
    case 'Bukit':
    case 'Nusa Dua':
      return 'Bukit / Uluwatu';
    case 'Kuta':
      return 'Kuta / Airport Reefs';
    case 'Sanur':
      return 'Sanur';
    case 'Keramas':
    case 'East Bali':
      return 'Keramas / East Bali';
    case 'West Bali':
      return 'Medewi / West Bali';
    case 'Nusa Lembongan':
    case 'Nusa Ceningan':
      return 'Nusa Lembongan';
    default:
      return 'Bukit / Uluwatu';
  }
}

class _SpotCard extends ConsumerWidget {
  const _SpotCard({
    required this.spot,
    required this.isPremium,
    required this.isFavorite,
    required this.onFavoritePressed,
    this.includeCountry = true,
  });

  final SpotModel spot;
  final bool isPremium;
  final bool isFavorite;
  final VoidCallback onFavoritePressed;
  final bool includeCountry;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final location = includeCountry
        ? '${spot.area}, ${spot.region}, ${spot.country}'
        : '${spot.area}, ${spot.region}';
    final forecast = ref.watch(spotCardForecastProvider(spot.id));
    final forecastTextStyle = Theme.of(context).textTheme.bodyMedium?.copyWith(
      color: isPremium
          ? null
          : (Theme.of(context).brightness == Brightness.dark
                ? Theme.of(context).colorScheme.onSurfaceVariant
                : const Color(0xFF5D686B)),
    );

    return Card(
      margin: EdgeInsets.zero,
      child: ListTile(
        contentPadding: const EdgeInsets.all(16),
        title: Row(
          children: [
            Expanded(child: Text(spot.name)),
            _FavoriteButton(
              isFavorite: isFavorite,
              onPressed: onFavoritePressed,
            ),
          ],
        ),
        subtitle: Text('$location\n${spot.summary}'),
        isThreeLine: true,
        trailing: forecast.when(
          data: (row) => row == null
              ? const SizedBox.shrink()
              : Column(
                  mainAxisSize: MainAxisSize.min,
                  crossAxisAlignment: CrossAxisAlignment.end,
                  children: [
                    Text(row.waveDisplay, style: forecastTextStyle),
                    if (row.swellDirectionDisplay != null)
                      Text(
                        row.swellDirectionDisplay!,
                        style: Theme.of(context).textTheme.bodySmall,
                      ),
                  ],
                ),
          loading: () => const SizedBox(
            width: 18,
            height: 18,
            child: CircularProgressIndicator(strokeWidth: 2),
          ),
          error: (_, _) => const SizedBox.shrink(),
        ),
        onTap: () => context.push('/spot/${spot.id}'),
      ),
    );
  }
}

class _FavoriteButton extends StatelessWidget {
  const _FavoriteButton({required this.isFavorite, required this.onPressed});

  final bool isFavorite;
  final VoidCallback onPressed;

  @override
  Widget build(BuildContext context) {
    return IconButton(
      onPressed: onPressed,
      visualDensity: VisualDensity.compact,
      constraints: const BoxConstraints(minWidth: 36, minHeight: 36),
      padding: EdgeInsets.zero,
      icon: Icon(
        isFavorite ? Icons.favorite : Icons.favorite_border,
        color: isFavorite ? _favoriteAccent : const Color(0xFF81949A),
      ),
      tooltip: isFavorite ? 'Remove favorite' : 'Save favorite',
    );
  }
}

class _EmptySpotsState extends StatelessWidget {
  const _EmptySpotsState();
  @override
  Widget build(BuildContext context) {
    return Center(
      child: Card(
        child: Padding(
          padding: const EdgeInsets.all(24),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              const Icon(Icons.favorite_border, size: 34),
              const SizedBox(height: 12),
              Text(
                'No spots available',
                style: Theme.of(context).textTheme.titleLarge,
              ),
              const SizedBox(height: 8),
              const Text('Try again in a moment.', textAlign: TextAlign.center),
            ],
          ),
        ),
      ),
    );
  }
}
