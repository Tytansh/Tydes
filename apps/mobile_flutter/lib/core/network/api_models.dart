import 'chat_media_models.dart';

class UserProfile {
  UserProfile({
    required this.id,
    required this.email,
    required this.displayName,
    required this.handle,
    required this.bio,
    required this.surfSkill,
    required this.avatarUrl,
    this.coverUrl,
    required this.homeRegion,
    required this.locale,
    required this.premium,
    this.emailVerified = false,
    required this.freeLiveSpotId,
    this.freeLiveSpotChangedAt,
    required this.adsEnabled,
    required this.favoriteSpotIds,
  });

  final String id;
  final String email;
  final String displayName;
  final String handle;
  final String bio;
  final String surfSkill;
  final String? avatarUrl;
  final String? coverUrl;
  final String homeRegion;
  final String locale;
  final bool premium;
  final bool emailVerified;
  final String? freeLiveSpotId;
  final DateTime? freeLiveSpotChangedAt;
  final bool adsEnabled;
  final List<String> favoriteSpotIds;

  bool canAccessLiveForecast(String spotId) {
    return premium || freeLiveSpotId == spotId;
  }

  bool canChangeFreeLiveSpot(DateTime now) {
    if (premium || freeLiveSpotId == null || freeLiveSpotChangedAt == null) {
      return true;
    }
    return now.difference(freeLiveSpotChangedAt!) >= const Duration(hours: 24);
  }

  Duration? freeLiveSpotChangeRemaining(DateTime now) {
    if (canChangeFreeLiveSpot(now) || freeLiveSpotChangedAt == null) {
      return null;
    }
    final nextChange = freeLiveSpotChangedAt!.add(const Duration(hours: 24));
    return nextChange.difference(now);
  }

  UserProfile copyWith({
    String? id,
    String? email,
    String? displayName,
    String? handle,
    String? bio,
    String? surfSkill,
    String? avatarUrl,
    String? coverUrl,
    bool clearCoverUrl = false,
    String? homeRegion,
    String? locale,
    bool? premium,
    bool? emailVerified,
    String? freeLiveSpotId,
    DateTime? freeLiveSpotChangedAt,
    bool clearFreeLiveSpotId = false,
    bool? adsEnabled,
    List<String>? favoriteSpotIds,
  }) => UserProfile(
    id: id ?? this.id,
    email: email ?? this.email,
    displayName: displayName ?? this.displayName,
    handle: handle ?? this.handle,
    bio: bio ?? this.bio,
    surfSkill: surfSkill ?? this.surfSkill,
    avatarUrl: avatarUrl ?? this.avatarUrl,
    coverUrl: clearCoverUrl ? null : (coverUrl ?? this.coverUrl),
    homeRegion: homeRegion ?? this.homeRegion,
    locale: locale ?? this.locale,
    premium: premium ?? this.premium,
    emailVerified: emailVerified ?? this.emailVerified,
    freeLiveSpotId: clearFreeLiveSpotId
        ? null
        : (freeLiveSpotId ?? this.freeLiveSpotId),
    freeLiveSpotChangedAt: freeLiveSpotChangedAt ?? this.freeLiveSpotChangedAt,
    adsEnabled: adsEnabled ?? this.adsEnabled,
    favoriteSpotIds: favoriteSpotIds ?? this.favoriteSpotIds,
  );

  factory UserProfile.fromJson(Map<String, dynamic> json) => UserProfile(
    id: json['id'] as String,
    email: json['email'] as String,
    displayName: json['display_name'] as String,
    handle:
        json['handle'] as String? ?? (json['email'] as String).split('@').first,
    bio: json['bio'] as String? ?? '',
    surfSkill: json['surf_skill'] as String? ?? '',
    avatarUrl: json['avatar_url'] as String?,
    coverUrl: json['cover_url'] as String?,
    homeRegion: json['home_region'] as String,
    locale: json['locale'] as String,
    premium: json['premium'] as bool? ?? false,
    emailVerified: json['email_verified'] as bool? ?? false,
    freeLiveSpotId: json['free_live_spot_id'] as String?,
    freeLiveSpotChangedAt: _parseOptionalDateTime(
      json['free_live_spot_changed_at'],
    ),
    adsEnabled: json['ads_enabled'] as bool? ?? true,
    favoriteSpotIds: List<String>.from(
      json['favorite_spot_ids'] as List<dynamic>? ?? const [],
    ),
  );
}

class AdminUserAccount {
  const AdminUserAccount({
    required this.email,
    required this.userId,
    required this.handle,
    required this.displayName,
    required this.emailVerified,
    required this.premium,
    required this.banned,
  });

  final String email;
  final String userId;
  final String handle;
  final String displayName;
  final bool emailVerified;
  final bool premium;
  final bool banned;

  factory AdminUserAccount.fromJson(Map<String, dynamic> json) =>
      AdminUserAccount(
        email: json['email'] as String? ?? '',
        userId: json['user_id'] as String? ?? '',
        handle: json['handle'] as String? ?? '',
        displayName: json['display_name'] as String? ?? '',
        emailVerified: json['email_verified'] as bool? ?? false,
        premium: json['premium'] as bool? ?? false,
        banned: json['banned'] as bool? ?? false,
      );
}

class AdminReport {
  const AdminReport({
    required this.id,
    required this.reporterUserId,
    required this.targetType,
    required this.targetId,
    required this.reason,
    required this.createdAt,
    required this.reporterHandle,
    required this.reporterDisplayName,
    required this.reportedUserId,
    required this.reportedHandle,
    required this.reportedDisplayName,
    required this.targetAvailable,
    this.targetPreview = '',
    this.status = 'open',
    this.dismissedAt,
  });

  final String id;
  final String reporterUserId;
  final String targetType;
  final String targetId;
  final String reason;
  final DateTime? createdAt;
  final String reporterHandle;
  final String reporterDisplayName;
  final String? reportedUserId;
  final String reportedHandle;
  final String reportedDisplayName;
  final bool targetAvailable;
  final String targetPreview;
  final String status;
  final DateTime? dismissedAt;

  bool get isDismissed => status == 'dismissed';

  AdminReport withDismissed(bool dismissed) => AdminReport(
    id: id,
    reporterUserId: reporterUserId,
    targetType: targetType,
    targetId: targetId,
    reason: reason,
    createdAt: createdAt,
    reporterHandle: reporterHandle,
    reporterDisplayName: reporterDisplayName,
    reportedUserId: reportedUserId,
    reportedHandle: reportedHandle,
    reportedDisplayName: reportedDisplayName,
    targetAvailable: targetAvailable,
    targetPreview: targetPreview,
    status: dismissed ? 'dismissed' : 'open',
    dismissedAt: dismissed ? dismissedAt : null,
  );

  factory AdminReport.fromJson(Map<String, dynamic> json) => AdminReport(
    id: json['id'] as String? ?? '',
    reporterUserId: json['reporter_user_id'] as String? ?? '',
    targetType: json['target_type'] as String? ?? '',
    targetId: json['target_id'] as String? ?? '',
    reason: json['reason'] as String? ?? '',
    createdAt: _parseOptionalDateTime(json['created_at']),
    reporterHandle: json['reporter_handle'] as String? ?? '',
    reporterDisplayName: json['reporter_display_name'] as String? ?? '',
    reportedUserId: json['reported_user_id'] as String?,
    reportedHandle: json['reported_handle'] as String? ?? '',
    reportedDisplayName: json['reported_display_name'] as String? ?? '',
    targetAvailable: json['target_available'] as bool? ?? false,
    targetPreview: json['target_preview'] as String? ?? '',
    status: json['status'] as String? ?? 'open',
    dismissedAt: _parseOptionalDateTime(json['dismissed_at']),
  );
}

DateTime? _parseOptionalDateTime(Object? value) {
  if (value is! String || value.isEmpty) return null;
  return DateTime.tryParse(value);
}

class SpotModel {
  SpotModel({
    required this.id,
    required this.name,
    required this.country,
    required this.region,
    required this.area,
    required this.latitude,
    required this.longitude,
    required this.difficulty,
    required this.bestMonths,
    required this.waveHeightM,
    required this.waterTempC,
    required this.imageUrl,
    required this.summary,
  });

  final String id;
  final String name;
  final String country;
  final String region;
  final String area;
  final double latitude;
  final double longitude;
  final String difficulty;
  final List<String> bestMonths;
  final double waveHeightM;
  final double waterTempC;
  final String imageUrl;
  final String summary;

  String get waveLevel => waveLevelForHeight(waveHeightM);

  factory SpotModel.fromJson(Map<String, dynamic> json) => SpotModel(
    id: json['id'] as String,
    name: json['name'] as String,
    country: json['country'] as String,
    region: json['region'] as String,
    area: json['area'] as String? ?? json['region'] as String,
    latitude: (json['latitude'] as num).toDouble(),
    longitude: (json['longitude'] as num).toDouble(),
    difficulty: json['difficulty'] as String,
    bestMonths: List<String>.from(json['best_months'] as List<dynamic>),
    waveHeightM: (json['wave_height_m'] as num).toDouble(),
    waterTempC: (json['water_temp_c'] as num).toDouble(),
    imageUrl: json['image_url'] as String,
    summary: json['summary'] as String,
  );
}

String waveLevelForHeight(double waveHeightM) {
  final roundedWaveHeightM = double.parse(waveHeightM.toStringAsFixed(1));
  if (roundedWaveHeightM <= 1.4) return 'beginner';
  if (roundedWaveHeightM < 2.0) return 'intermediate';
  return 'advanced';
}

class ForecastModel {
  ForecastModel({
    required this.id,
    required this.spotId,
    required this.day,
    required this.waveHeightM,
    required this.waveHeightMinM,
    required this.waveHeightMaxM,
    required this.periodS,
    required this.windKts,
    required this.windKtsMin,
    required this.windKtsMax,
    required this.quality,
    required this.swellWaveHeightM,
    required this.swellWaveDirectionDeg,
    required this.windWaveHeightM,
    required this.waveDirectionDeg,
    required this.seaSurfaceTemperatureC,
    required this.source,
    required this.confidence,
    required this.confidenceNote,
  });

  final String id;
  final String spotId;
  final String day;
  final double? waveHeightM;
  final double? waveHeightMinM;
  final double? waveHeightMaxM;
  final int? periodS;
  final double? windKts;
  final double? windKtsMin;
  final double? windKtsMax;
  final String quality;
  final double? swellWaveHeightM;
  final int? swellWaveDirectionDeg;
  final double? windWaveHeightM;
  final int? waveDirectionDeg;
  final double? seaSurfaceTemperatureC;
  final String source;
  final String confidence;
  final String? confidenceNote;

  bool get isLive => confidence == 'live';

  double? get representativeWaveHeightM {
    if (waveHeightM != null) return waveHeightM;
    if (waveHeightMinM != null && waveHeightMaxM != null) {
      return (waveHeightMinM! + waveHeightMaxM!) / 2;
    }
    return waveHeightMaxM ?? waveHeightMinM;
  }

  String? get waveLevel {
    final waveHeightM = representativeWaveHeightM;
    if (waveHeightM == null) return null;
    return waveLevelForHeight(waveHeightM);
  }

  String get waveDisplay {
    if (waveHeightMinM != null && waveHeightMaxM != null) {
      return '${_formatDecimal(waveHeightMinM!)}-${_formatDecimal(waveHeightMaxM!)}m';
    }
    if (waveHeightM != null) {
      if (!isLive) {
        final min = source == 'open-meteo'
            ? (waveHeightM! - 0.1).clamp(0.0, double.infinity)
            : waveHeightM!;
        final max = source == 'open-meteo'
            ? waveHeightM! + 0.1
            : waveHeightM! + 0.2;
        return '${_formatDecimal(min)}-${_formatDecimal(max)}m';
      }
      return '${_formatDecimal(waveHeightM!)}m';
    }
    return 'Unavailable';
  }

  String get waveSummaryDisplay {
    final waveHeightM = representativeWaveHeightM;
    if (waveHeightM == null) return 'Unavailable';
    return '${_formatDecimal(waveHeightM)}m';
  }

  String? get windDisplay {
    if (windKtsMin != null && windKtsMax != null) {
      return '${_formatDecimal(windKtsMin!)}-${_formatDecimal(windKtsMax!)}kts';
    }
    if (windKts != null) {
      return '${_formatDecimal(windKts!)}kts';
    }
    return null;
  }

  String? get swellDirectionDisplay {
    final degrees = swellWaveDirectionDeg ?? waveDirectionDeg;
    if (degrees == null) return null;
    return _compassDirection(degrees);
  }

  factory ForecastModel.fromJson(Map<String, dynamic> json) => ForecastModel(
    id: json['id'] as String,
    spotId: json['spot_id'] as String,
    day: json['day'] as String,
    waveHeightM: (json['wave_height_m'] as num?)?.toDouble(),
    waveHeightMinM: (json['wave_height_min_m'] as num?)?.toDouble(),
    waveHeightMaxM: (json['wave_height_max_m'] as num?)?.toDouble(),
    periodS: json['period_s'] as int?,
    windKts: (json['wind_kts'] as num?)?.toDouble(),
    windKtsMin: (json['wind_kts_min'] as num?)?.toDouble(),
    windKtsMax: (json['wind_kts_max'] as num?)?.toDouble(),
    quality: json['quality'] as String,
    swellWaveHeightM: (json['swell_wave_height_m'] as num?)?.toDouble(),
    swellWaveDirectionDeg: (json['swell_wave_direction_deg'] as num?)?.round(),
    windWaveHeightM: (json['wind_wave_height_m'] as num?)?.toDouble(),
    waveDirectionDeg: (json['wave_direction_deg'] as num?)?.round(),
    seaSurfaceTemperatureC: (json['sea_surface_temperature_c'] as num?)
        ?.toDouble(),
    source: json['source'] as String? ?? 'seed',
    confidence: json['confidence'] as String? ?? 'estimated',
    confidenceNote: json['confidence_note'] as String?,
  );
}

class NextSwellModel {
  NextSwellModel({
    this.picks = const [],
    this.watchGroup,
    required this.available,
    required this.spotId,
    required this.spotName,
    required this.destination,
    required this.country,
    required this.region,
    required this.area,
    required this.bestDay,
    required this.waveHeightM,
    required this.swellHeightM,
    required this.periodS,
    required this.windKts,
    required this.quality,
    required this.source,
    required this.confidence,
    required this.updatedAt,
    required this.summary,
    required this.note,
  });

  final bool available;
  final String? spotId;
  final String? spotName;
  final String? destination;
  final String? country;
  final String? region;
  final String? area;
  final String? bestDay;
  final double? waveHeightM;
  final double? swellHeightM;
  final int? periodS;
  final double? windKts;
  final String quality;
  final String source;
  final String confidence;
  final String updatedAt;
  final String? summary;
  final String note;
  final List<NextSwellModel> picks;
  final String? watchGroup;

  String get group =>
      watchGroup ??
      (country == 'Indonesia' && region == 'Bali'
          ? 'bali'
          : country == 'Australia'
          ? 'australia'
          : 'elsewhere');

  /// Filters the one cached scan; changing regions never fetches again.
  List<NextSwellModel> watchPicks(String scope) {
    final seen = <String>{};
    final availablePicks = (picks.isNotEmpty ? picks : [if (available) this])
        .where(
          (pick) =>
              pick.available &&
              pick.confidence == 'live' &&
              pick.spotId != null &&
              seen.add(pick.spotId!),
        )
        .toList();
    if (scope != 'worldwide') {
      return availablePicks
          .where((pick) => pick.group == scope)
          .take(3)
          .toList();
    }
    final selected = <NextSwellModel>[];
    final groups = <String>{};
    final regions = <String>{};
    for (final pick in availablePicks) {
      if (groups.add(pick.group)) {
        selected.add(pick);
        regions.add('${pick.country}/${pick.region}');
      }
      if (selected.length == 3) return selected;
    }
    for (final pick in availablePicks) {
      if (!selected.contains(pick) &&
          regions.add('${pick.country}/${pick.region}')) {
        selected.add(pick);
      }
      if (selected.length == 3) return selected;
    }
    for (final pick in availablePicks) {
      if (!selected.contains(pick)) selected.add(pick);
      if (selected.length == 3) break;
    }
    return selected;
  }

  factory NextSwellModel.unavailable({String? summary}) => NextSwellModel(
    available: false,
    spotId: null,
    spotName: null,
    destination: null,
    country: null,
    region: null,
    area: null,
    bestDay: null,
    waveHeightM: null,
    swellHeightM: null,
    periodS: null,
    windKts: null,
    quality: 'poor',
    source: 'open-meteo',
    confidence: 'estimated',
    updatedAt: DateTime.now().toUtc().toIso8601String(),
    summary:
        summary ?? 'No travel-worthy swell stands out in the next five days.',
    note: 'Forecast-model guidance for trip planning, not a safety call.',
  );

  factory NextSwellModel.fromJson(
    Map<String, dynamic> json, {
    bool includePicks = true,
  }) => NextSwellModel(
    watchGroup: json['watch_group'] as String?,
    picks: includePicks && json['picks'] is List
        ? [
            for (final raw in (json['picks'] as List).take(9))
              if (raw is Map)
                NextSwellModel.fromJson(
                  Map<String, dynamic>.from(raw),
                  includePicks: false,
                ),
          ]
        : const [],
    available: json['available'] as bool? ?? false,
    spotId: json['spot_id'] as String?,
    spotName: json['spot_name'] as String?,
    destination: json['destination'] as String?,
    country: json['country'] as String?,
    region: json['region'] as String?,
    area: json['area'] as String?,
    bestDay: json['best_day'] as String?,
    waveHeightM: (json['wave_height_m'] as num?)?.toDouble(),
    swellHeightM: (json['swell_height_m'] as num?)?.toDouble(),
    periodS: json['period_s'] as int?,
    windKts: (json['wind_kts'] as num?)?.toDouble(),
    quality: json['quality'] as String? ?? 'poor',
    source: json['source'] as String? ?? 'open-meteo',
    confidence: json['confidence'] as String? ?? 'estimated',
    updatedAt:
        json['updated_at'] as String? ??
        DateTime.now().toUtc().toIso8601String(),
    summary: json['summary'] as String?,
    note:
        json['note'] as String? ??
        'Forecast-model guidance for trip planning, not a safety call.',
  );
}

String _compassDirection(int degrees) {
  const labels = ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'];
  final normalized = degrees % 360;
  final index = ((normalized + 22.5) ~/ 45) % labels.length;
  return labels[index];
}

class TideForecastModel {
  TideForecastModel({
    required this.spotId,
    required this.available,
    required this.stationName,
    required this.stationDistanceKm,
    required this.source,
    required this.events,
    required this.note,
    this.samples = const [],
    this.timezone,
    this.datum,
    this.fetchedAt,
  });

  final String spotId;
  final bool available;
  final String? stationName;
  final double? stationDistanceKm;
  final String source;
  final List<TideEventModel> events;
  final String? note;
  final List<TideSampleModel> samples;
  final String? timezone;
  final String? datum;
  final DateTime? fetchedAt;

  factory TideForecastModel.unavailable(String spotId) => TideForecastModel(
    spotId: spotId,
    available: false,
    stationName: null,
    stationDistanceKm: null,
    source: 'unavailable',
    events: const [],
    note: 'Tide data is unavailable right now.',
  );

  factory TideForecastModel.fromJson(Map<String, dynamic> json) =>
      TideForecastModel(
        spotId: json['spot_id'] as String,
        available: json['available'] as bool? ?? false,
        stationName: json['station_name'] as String?,
        stationDistanceKm: (json['station_distance_km'] as num?)?.toDouble(),
        source: json['source'] as String? ?? 'unavailable',
        events: (json['events'] as List<dynamic>? ?? const [])
            .map(
              (item) => TideEventModel.fromJson(item as Map<String, dynamic>),
            )
            .toList(),
        note: json['note'] as String?,
        samples: (json['samples'] as List<dynamic>? ?? const [])
            .whereType<Map<String, dynamic>>()
            .where(
              (item) =>
                  item['height_m'] is num &&
                  (item['height_m'] as num).toDouble().isFinite &&
                  DateTime.tryParse(item['time'] as String? ?? '') != null,
            )
            .map(TideSampleModel.fromJson)
            .toList(growable: false),
        timezone: json['timezone'] as String?,
        datum: json['datum'] as String?,
        fetchedAt: DateTime.tryParse(json['fetched_at'] as String? ?? ''),
      );
}

class TideSampleModel {
  const TideSampleModel({
    required this.time,
    required this.heightM,
    this.localDate,
    this.localTime,
  });

  final String time;
  final double heightM;
  final String? localDate;
  final String? localTime;

  factory TideSampleModel.fromJson(Map<String, dynamic> json) =>
      TideSampleModel(
        time: json['time'] as String,
        heightM: (json['height_m'] as num).toDouble(),
        localDate: json['local_date'] as String?,
        localTime: json['local_time'] as String?,
      );
}

class TideEventModel {
  TideEventModel({
    required this.type,
    required this.time,
    required this.localTime,
    required this.localDate,
    required this.heightM,
  });

  final String type;
  final String time;
  final String localTime;
  final String localDate;
  final double? heightM;

  String get label => type == 'high' ? 'High' : 'Low';

  String get heightDisplay =>
      heightM == null ? '' : ' • ${_formatDecimal(heightM!)}m';

  factory TideEventModel.fromJson(Map<String, dynamic> json) => TideEventModel(
    type: json['type'] as String,
    time: json['time'] as String,
    localTime: json['local_time'] as String,
    localDate: json['local_date'] as String,
    heightM: (json['height_m'] as num?)?.toDouble(),
  );
}

class SurfWindowModel {
  SurfWindowModel({
    required this.spotId,
    required this.available,
    required this.day,
    required this.bestStartLabel,
    required this.bestEndLabel,
    required this.rating,
    required this.summary,
    required this.hours,
    required this.source,
    required this.confidence,
    required this.note,
  });

  final String spotId;
  final bool available;
  final String? day;
  final String? bestStartLabel;
  final String? bestEndLabel;
  final String rating;
  final String? summary;
  final List<SurfWindowHourModel> hours;
  final String source;
  final String confidence;
  final String? note;

  bool get isLive => confidence == 'live';

  factory SurfWindowModel.fromJson(Map<String, dynamic> json) =>
      SurfWindowModel(
        spotId: json['spot_id'] as String,
        available: json['available'] as bool? ?? false,
        day: json['day'] as String?,
        bestStartLabel: json['best_start_label'] as String?,
        bestEndLabel: json['best_end_label'] as String?,
        rating: json['rating'] as String? ?? 'poor',
        summary: json['summary'] as String?,
        hours: (json['hours'] as List<dynamic>? ?? const [])
            .map(
              (item) =>
                  SurfWindowHourModel.fromJson(item as Map<String, dynamic>),
            )
            .toList(),
        source: json['source'] as String? ?? 'open-meteo',
        confidence: json['confidence'] as String? ?? 'estimated',
        note: json['note'] as String?,
      );
}

class SurfWindowHourModel {
  SurfWindowHourModel({
    required this.time,
    required this.label,
    required this.waveHeightM,
    required this.periodS,
    required this.windKts,
    required this.score,
  });

  final String time;
  final String label;
  final double waveHeightM;
  final int periodS;
  final double windKts;
  final double score;

  factory SurfWindowHourModel.fromJson(Map<String, dynamic> json) =>
      SurfWindowHourModel(
        time: json['time'] as String,
        label: json['label'] as String,
        waveHeightM: (json['wave_height_m'] as num).toDouble(),
        periodS: json['period_s'] as int,
        windKts: (json['wind_kts'] as num).toDouble(),
        score: (json['score'] as num).toDouble(),
      );
}

String _formatDecimal(double value) {
  final rounded = value.toStringAsFixed(1);
  return rounded.endsWith('.0')
      ? rounded.substring(0, rounded.length - 2)
      : rounded;
}

class TripModel {
  TripModel({
    required this.id,
    required this.title,
    required this.destination,
    required this.startDate,
    required this.endDate,
    required this.travelers,
    required this.notes,
    required this.budgetUsd,
  });

  final String id;
  final String title;
  final String destination;
  final String startDate;
  final String endDate;
  final int travelers;
  final String notes;
  final int budgetUsd;

  factory TripModel.fromJson(Map<String, dynamic> json) => TripModel(
    id: json['id'] as String,
    title: json['title'] as String,
    destination: json['destination'] as String,
    startDate: json['start_date'] as String,
    endDate: json['end_date'] as String,
    travelers: json['travelers'] as int? ?? 1,
    notes: json['notes'] as String? ?? '',
    budgetUsd: json['budget_usd'] as int? ?? 0,
  );
}

class AlertModel {
  AlertModel({
    required this.id,
    required this.spotId,
    required this.waveEnabled,
    required this.minWaveHeightM,
    required this.windEnabled,
    required this.maxWindKts,
    required this.tideEnabled,
    required this.tideType,
    required this.tideOffsetHours,
    required this.enabled,
    this.status = 'watching',
    this.statusReason,
    this.pauseReason,
    this.lastEvaluatedAt,
    this.lastTriggeredAt,
    required this.nextCheckAt,
  });

  final String id;
  final String spotId;
  final bool waveEnabled;
  final double? minWaveHeightM;
  final bool windEnabled;
  final int? maxWindKts;
  final bool tideEnabled;
  final String? tideType;
  final int? tideOffsetHours;
  final bool enabled;
  final String status;
  final String? statusReason;
  final String? pauseReason;
  final String? lastEvaluatedAt;
  final String? lastTriggeredAt;
  final String nextCheckAt;

  factory AlertModel.fromJson(Map<String, dynamic> json) => AlertModel(
    id: json['id'] as String,
    spotId: json['spot_id'] as String,
    waveEnabled: json['wave_enabled'] as bool? ?? true,
    minWaveHeightM: (json['min_wave_height_m'] as num?)?.toDouble(),
    windEnabled: json['wind_enabled'] as bool? ?? true,
    maxWindKts: json['max_wind_kts'] as int?,
    tideEnabled: json['tide_enabled'] as bool? ?? false,
    tideType: json['tide_type'] as String?,
    tideOffsetHours: json['tide_offset_hours'] as int?,
    enabled: json['enabled'] as bool? ?? true,
    status: json['status'] as String? ?? 'watching',
    statusReason: json['status_reason'] as String?,
    pauseReason: json['pause_reason'] as String?,
    lastEvaluatedAt: json['last_evaluated_at'] as String?,
    lastTriggeredAt: json['last_triggered_at'] as String?,
    nextCheckAt: json['next_check_at'] as String,
  );
}

class FriendProfileModel {
  FriendProfileModel({
    required this.id,
    required this.displayName,
    required this.homeRegion,
    required this.avatarEmoji,
    required this.vibe,
  });

  final String id;
  final String displayName;
  final String homeRegion;
  final String avatarEmoji;
  final String vibe;

  factory FriendProfileModel.fromJson(Map<String, dynamic> json) =>
      FriendProfileModel(
        id: json['id'] as String,
        displayName: json['display_name'] as String,
        homeRegion: json['home_region'] as String,
        avatarEmoji: json['avatar_emoji'] as String,
        vibe: json['vibe'] as String,
      );
}

class SocialPostModel {
  SocialPostModel({
    required this.id,
    required this.userId,
    required this.authorName,
    required this.authorHandle,
    required this.authorAvatarUrl,
    required this.authorPremium,
    required this.spotId,
    required this.postType,
    required this.visibility,
    required this.body,
    required this.media,
    required this.meetupDate,
    this.meetupEndDate,
    required this.createdAt,
    this.likeCount = 0,
    this.repostCount = 0,
    this.rsvpCount = 0,
    this.chatMuted = false,
    this.chatLeft = false,
    this.chatLastMessageAt,
  });

  final String id;
  final String userId;
  final String authorName;
  final String? authorHandle;
  final String? authorAvatarUrl;
  final bool authorPremium;
  final String? spotId;
  final String postType;
  final String visibility;
  final String body;
  final List<SocialMediaAttachmentModel> media;
  final String? meetupDate;
  final String? meetupEndDate;
  final String createdAt;
  final int likeCount;
  final int repostCount;
  final int rsvpCount;
  // Private event-inbox metadata, absent from ordinary/public post responses.
  final bool chatMuted;
  final bool chatLeft;
  final String? chatLastMessageAt;

  factory SocialPostModel.fromJson(
    Map<String, dynamic> json,
  ) => SocialPostModel(
    id: json['id'] as String,
    userId: json['user_id'] as String,
    authorName: json['author_name'] as String,
    authorHandle: json['author_handle'] as String?,
    authorAvatarUrl: json['author_avatar_url'] as String?,
    authorPremium: json['author_premium'] as bool? ?? false,
    spotId: json['spot_id'] as String?,
    postType: json['post_type'] as String,
    visibility: json['visibility'] as String? ?? 'public',
    body: json['body'] as String,
    media: (json['media'] as List<dynamic>? ?? const [])
        .map(
          (item) =>
              SocialMediaAttachmentModel.fromJson(item as Map<String, dynamic>),
        )
        .toList(),
    meetupDate: json['meetup_date'] as String?,
    meetupEndDate: json['meetup_end_date'] as String?,
    createdAt: json['created_at'] as String,
    likeCount: json['like_count'] as int? ?? 0,
    repostCount: json['repost_count'] as int? ?? 0,
    rsvpCount: json['rsvp_count'] as int? ?? 0,
    chatMuted: json['chat_muted'] as bool? ?? false,
    chatLeft: json['chat_left'] as bool? ?? false,
    chatLastMessageAt: json['chat_last_message_at'] as String?,
  );
}

class EventAttendeeModel {
  const EventAttendeeModel({
    required this.userId,
    required this.displayName,
    required this.handle,
    required this.avatarUrl,
    required this.premium,
    required this.organizer,
  });

  final String userId;
  final String displayName;
  final String? handle;
  final String? avatarUrl;
  final bool premium;
  final bool organizer;

  factory EventAttendeeModel.fromJson(Map<String, dynamic> json) =>
      EventAttendeeModel(
        userId: json['user_id'] as String,
        displayName: json['display_name'] as String,
        handle: json['handle'] as String?,
        avatarUrl: json['avatar_url'] as String?,
        premium: json['premium'] as bool? ?? false,
        organizer: json['organizer'] as bool? ?? false,
      );
}

class EventChatMessageModel {
  const EventChatMessageModel({
    required this.id,
    required this.postId,
    required this.userId,
    required this.authorName,
    required this.authorHandle,
    required this.authorAvatarUrl,
    required this.text,
    required this.createdAt,
    this.attachment,
    this.clientMessageId,
  });

  final String id;
  final String postId;
  final String userId;
  final String authorName;
  final String? authorHandle;
  final String? authorAvatarUrl;
  final String text;
  final String createdAt;
  final ChatMediaAttachment? attachment;
  final String? clientMessageId;

  factory EventChatMessageModel.fromJson(Map<String, dynamic> json) =>
      EventChatMessageModel(
        id: json['id'] as String,
        postId: json['post_id'] as String,
        userId: json['user_id'] as String,
        authorName: json['author_name'] as String,
        authorHandle: json['author_handle'] as String?,
        authorAvatarUrl: json['author_avatar_url'] as String?,
        text: json['text'] as String,
        createdAt: json['created_at'] as String,
        clientMessageId: json['client_message_id'] as String?,
        attachment: json['attachment'] is Map
            ? ChatMediaAttachment.fromJson(
                Map<String, dynamic>.from(json['attachment'] as Map),
              )
            : null,
      );
}

class SocialMediaAttachmentModel {
  SocialMediaAttachmentModel({
    required this.id,
    required this.mediaType,
    required this.url,
    required this.thumbnailUrl,
    required this.fallbackUrl,
    required this.width,
    required this.height,
    required this.altText,
    this.dimensionsVerified = false,
  });

  final String id;
  final String mediaType;
  final String url;
  final String thumbnailUrl;
  final String? fallbackUrl;
  final int? width;
  final int? height;
  final String? altText;
  final bool dimensionsVerified;

  Map<String, dynamic> toJson() => {
    'id': id,
    'media_type': mediaType,
    'url': url,
    'thumbnail_url': thumbnailUrl,
    'fallback_url': fallbackUrl,
    'width': width,
    'height': height,
    'alt_text': altText,
    'dimensions_verified': dimensionsVerified,
  };

  factory SocialMediaAttachmentModel.fromJson(Map<String, dynamic> json) =>
      SocialMediaAttachmentModel(
        id: json['id'] as String,
        mediaType: json['media_type'] as String? ?? 'photo',
        url: json['url'] as String,
        thumbnailUrl: json['thumbnail_url'] as String,
        fallbackUrl: json['fallback_url'] as String?,
        width: json['width'] as int?,
        height: json['height'] as int?,
        altText: json['alt_text'] as String?,
        dimensionsVerified: json['dimensions_verified'] == true,
      );
}

class SocialCommentModel {
  SocialCommentModel({
    required this.id,
    required this.postId,
    required this.userId,
    required this.authorName,
    required this.authorHandle,
    required this.authorAvatarUrl,
    required this.authorPremium,
    required this.text,
    required this.replyToCommentId,
    required this.createdAt,
  });

  final String id;
  final String postId;
  final String userId;
  final String authorName;
  final String? authorHandle;
  final String? authorAvatarUrl;
  final bool authorPremium;
  final String text;
  final String? replyToCommentId;
  final String createdAt;

  factory SocialCommentModel.fromJson(Map<String, dynamic> json) =>
      SocialCommentModel(
        id: json['id'] as String,
        postId: json['post_id'] as String,
        userId: json['user_id'] as String,
        authorName: json['author_name'] as String,
        authorHandle: json['author_handle'] as String?,
        authorAvatarUrl: json['author_avatar_url'] as String?,
        authorPremium: json['author_premium'] as bool? ?? false,
        text: json['text'] as String,
        replyToCommentId: json['reply_to_comment_id'] as String?,
        createdAt: json['created_at'] as String,
      );
}

class SocialEngagementModel {
  SocialEngagementModel({
    required this.likedPostIds,
    required this.repostedPostIds,
    required this.reposts,
    required this.likedCommentIds,
    required this.rsvpPostIds,
    required this.comments,
  });

  final Set<String> likedPostIds;
  final List<String> repostedPostIds;
  final List<SocialRepostModel> reposts;
  final Set<String> likedCommentIds;
  final Set<String> rsvpPostIds;
  final List<SocialCommentModel> comments;

  factory SocialEngagementModel.fromJson(Map<String, dynamic> json) =>
      SocialEngagementModel(
        likedPostIds: Set<String>.from(
          json['liked_post_ids'] as List<dynamic>? ?? const [],
        ),
        repostedPostIds: List<String>.from(
          json['reposted_post_ids'] as List<dynamic>? ?? const [],
        ),
        reposts: (json['reposts'] as List<dynamic>? ?? const [])
            .map(
              (item) =>
                  SocialRepostModel.fromJson(item as Map<String, dynamic>),
            )
            .toList(),
        likedCommentIds: Set<String>.from(
          json['liked_comment_ids'] as List<dynamic>? ?? const [],
        ),
        rsvpPostIds: Set<String>.from(
          json['rsvp_post_ids'] as List<dynamic>? ?? const [],
        ),
        comments: (json['comments'] as List<dynamic>? ?? const [])
            .map(
              (item) =>
                  SocialCommentModel.fromJson(item as Map<String, dynamic>),
            )
            .toList(),
      );
}

class SocialRelationshipModel {
  SocialRelationshipModel({
    required this.followedUserIds,
    required this.followerUserIds,
    required this.blockedUserIds,
  });

  final Set<String> followedUserIds;
  final Set<String> followerUserIds;
  final Set<String> blockedUserIds;

  factory SocialRelationshipModel.fromJson(Map<String, dynamic> json) =>
      SocialRelationshipModel(
        followedUserIds: Set<String>.from(
          json['followed_user_ids'] as List<dynamic>? ?? const [],
        ),
        followerUserIds: Set<String>.from(
          json['follower_user_ids'] as List<dynamic>? ?? const [],
        ),
        blockedUserIds: Set<String>.from(
          json['blocked_user_ids'] as List<dynamic>? ?? const [],
        ),
      );
}

class SocialProfileModel {
  SocialProfileModel({
    required this.userId,
    required this.displayName,
    required this.handle,
    required this.avatarUrl,
    this.coverUrl,
    required this.premium,
    required this.location,
    required this.subtitle,
    required this.surfSkill,
  });

  final String userId;
  final String displayName;
  final String? handle;
  final String? avatarUrl;
  final String? coverUrl;
  final bool premium;
  final String? location;
  final String? subtitle;
  final String? surfSkill;

  factory SocialProfileModel.fromJson(Map<String, dynamic> json) =>
      SocialProfileModel(
        userId: json['user_id'] as String,
        displayName: json['display_name'] as String,
        handle: json['handle'] as String?,
        avatarUrl: json['avatar_url'] as String?,
        coverUrl: json['cover_url'] as String?,
        premium: json['premium'] as bool? ?? false,
        location: json['location'] as String?,
        subtitle: json['subtitle'] as String?,
        surfSkill: json['surf_skill'] as String?,
      );
}

class SocialNotificationModel {
  SocialNotificationModel({
    required this.id,
    required this.recipientUserId,
    required this.actorUserId,
    required this.actorName,
    required this.actorHandle,
    required this.actorAvatarUrl,
    required this.actorPremium,
    required this.type,
    required this.message,
    required this.postId,
    required this.preview,
    required this.createdAt,
    this.readAt,
  });

  final String id;
  final String recipientUserId;
  final String actorUserId;
  final String actorName;
  final String? actorHandle;
  final String? actorAvatarUrl;
  final bool actorPremium;
  final String type;
  final String message;
  final String? postId;
  final String? preview;
  final String createdAt;
  final String? readAt;

  factory SocialNotificationModel.fromJson(Map<String, dynamic> json) =>
      SocialNotificationModel(
        id: json['id'] as String,
        recipientUserId: json['recipient_user_id'] as String,
        actorUserId: json['actor_user_id'] as String,
        actorName: json['actor_name'] as String,
        actorHandle: json['actor_handle'] as String?,
        actorAvatarUrl: json['actor_avatar_url'] as String?,
        actorPremium: json['actor_premium'] as bool? ?? false,
        type: json['type'] as String,
        message: json['message'] as String,
        postId: json['post_id'] as String?,
        preview: json['preview'] as String?,
        createdAt: json['created_at'] as String,
        readAt: json['read_at'] as String?,
      );
}

class SocialRepostModel {
  SocialRepostModel({required this.postId, required this.createdAt});

  final String postId;
  final String createdAt;

  factory SocialRepostModel.fromJson(Map<String, dynamic> json) =>
      SocialRepostModel(
        postId: json['post_id'] as String,
        createdAt: json['created_at'] as String,
      );
}

class BillingPlanModel {
  BillingPlanModel({
    required this.id,
    required this.name,
    required this.priceUsdMonthly,
    required this.features,
  });

  final String id;
  final String name;
  final double priceUsdMonthly;
  final List<String> features;

  factory BillingPlanModel.fromJson(Map<String, dynamic> json) =>
      BillingPlanModel(
        id: json['id'] as String,
        name: json['name'] as String,
        priceUsdMonthly: (json['price_usd_monthly'] as num).toDouble(),
        features: List<String>.from(json['features'] as List<dynamic>),
      );
}

class AdModel {
  AdModel({
    required this.id,
    required this.title,
    required this.partner,
    required this.cta,
    required this.imageUrl,
    required this.placement,
  });

  final String id;
  final String title;
  final String partner;
  final String cta;
  final String imageUrl;
  final String placement;

  factory AdModel.fromJson(Map<String, dynamic> json) => AdModel(
    id: json['id'] as String,
    title: json['title'] as String,
    partner: json['partner'] as String,
    cta: json['cta'] as String,
    imageUrl: json['image_url'] as String,
    placement: json['placement'] as String,
  );
}

class DashboardModel {
  DashboardModel({
    required this.featuredSpot,
    required this.topForecast,
    required this.upcomingTrip,
    required this.alertsEnabled,
  });

  final SpotModel featuredSpot;
  final ForecastModel topForecast;
  final TripModel? upcomingTrip;
  final int alertsEnabled;

  factory DashboardModel.fromJson(Map<String, dynamic> json) => DashboardModel(
    featuredSpot: SpotModel.fromJson(
      json['featured_spot'] as Map<String, dynamic>,
    ),
    topForecast: ForecastModel.fromJson(
      json['top_forecast'] as Map<String, dynamic>,
    ),
    upcomingTrip: json['upcoming_trip'] == null
        ? null
        : TripModel.fromJson(json['upcoming_trip'] as Map<String, dynamic>),
    alertsEnabled: json['alerts_enabled'] as int? ?? 0,
  );
}
