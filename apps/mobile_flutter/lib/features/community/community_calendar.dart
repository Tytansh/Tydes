import 'package:flutter/material.dart';

import 'community_api.dart';

const communityWeekdays = [
  'Monday',
  'Tuesday',
  'Wednesday',
  'Thursday',
  'Friday',
  'Saturday',
  'Sunday',
];
const _months = [
  'Jan',
  'Feb',
  'Mar',
  'Apr',
  'May',
  'Jun',
  'Jul',
  'Aug',
  'Sep',
  'Oct',
  'Nov',
  'Dec',
];

DateTime communityWeekStart(DateTime baliDate, [int offset = 0]) =>
    DateTime.utc(
      baliDate.year,
      baliDate.month,
      baliDate.day,
    ).add(Duration(days: 1 - baliDate.weekday + 7 * offset));

class CommunityCalendar extends StatefulWidget {
  const CommunityCalendar({
    super.key,
    required this.guide,
    required this.onRefresh,
    required this.onVenue,
  });
  final CommunityJson guide;
  final Future<void> Function() onRefresh;
  final ValueChanged<CommunityJson> onVenue;
  @override
  State<CommunityCalendar> createState() => _CommunityCalendarState();
}

class _CommunityCalendarState extends State<CommunityCalendar> {
  int _week = 0;
  String _category = 'All';

  @override
  Widget build(BuildContext context) {
    final now = baliNow(DateTime.now());
    final monday = communityWeekStart(now, _week);
    final sunday = monday.add(const Duration(days: 6));
    final guide = widget.guide;
    final sources = guide['lineup_updates'] as List? ?? const [];
    final refreshed = sources.where((s) => s['state'] == 'current').length;
    final checked = DateTime.tryParse('${guide['checked_on']}T00:00:00Z');
    final unscheduled = (guide['venues'] as List).where(
      (v) =>
          v['category'] != 'Hostel' &&
          (v['recommended_days'] as List? ?? const []).isEmpty &&
          (v['nights'] as List).isEmpty &&
          (v['overrides'] as List? ?? const []).isEmpty &&
          (_category == 'All' || v['category'] == _category),
    );
    return RefreshIndicator(
      onRefresh: widget.onRefresh,
      child: ListView(
        key: const PageStorageKey('community-calendar'),
        padding: const EdgeInsets.fromLTRB(16, 10, 16, 32),
        children: [
          Row(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      'Your week in Uluwatu',
                      style: Theme.of(context).textTheme.titleLarge?.copyWith(
                        fontWeight: FontWeight.w800,
                      ),
                    ),
                    const SizedBox(height: 5),
                    const Text(
                      'Sunsets, live music & late nights',
                      style: TextStyle(fontSize: 14),
                    ),
                  ],
                ),
              ),
              IconButton(
                tooltip: 'About this calendar',
                icon: const Icon(Icons.info_outline, size: 21),
                onPressed: () => showDialog<void>(
                  context: context,
                  builder: (context) => AlertDialog(
                    title: const Text('About this calendar'),
                    content: SingleChildScrollView(
                      child: Text(
                        '${guide['notice']}\n\nWeekly guide checked ${guide['checked_on']}. Automatic dated programmes are checked separately where supported. A programme title is not necessarily a DJ name. Tap any place for sources and details.',
                      ),
                    ),
                    actions: [
                      TextButton(
                        onPressed: () => Navigator.pop(context),
                        child: const Text('Got it'),
                      ),
                    ],
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 12),
          Row(
            children: [
              IconButton(
                tooltip: 'Previous week',
                onPressed: _week <= -4 ? null : () => setState(() => _week--),
                icon: const Icon(Icons.chevron_left),
              ),
              Expanded(
                child: Column(
                  children: [
                    Text(
                      '${monday.day} ${_months[monday.month - 1]} – ${sunday.day} ${_months[sunday.month - 1]} ${sunday.year}',
                      style: const TextStyle(
                        fontSize: 16,
                        fontWeight: FontWeight.w700,
                      ),
                      textAlign: TextAlign.center,
                    ),
                    const Text(
                      'Bali time · WITA',
                      style: TextStyle(fontSize: 12),
                    ),
                  ],
                ),
              ),
              IconButton(
                tooltip: 'Next week',
                onPressed: _week >= 8 ? null : () => setState(() => _week++),
                icon: const Icon(Icons.chevron_right),
              ),
            ],
          ),
          Wrap(
            spacing: 8,
            runSpacing: 4,
            crossAxisAlignment: WrapCrossAlignment.center,
            children: [
              for (final category in ['All', 'Nightlife', 'Hostel'])
                FilterChip(
                  label: Text(category == 'Hostel' ? 'Hostels' : category),
                  selected: _category == category,
                  onSelected: (_) => setState(() => _category = category),
                ),
              if (_week != 0)
                TextButton(
                  onPressed: () => setState(() => _week = 0),
                  child: const Text('This week'),
                ),
            ],
          ),
          const SizedBox(height: 8),
          if (checked == null || now.difference(checked).inDays > 30)
            const Text(
              'Weekly nights need reconfirmation · check venue details',
              style: TextStyle(fontSize: 14),
            ),
          Text(
            refreshed > 0
                ? 'Automatic programmes: $refreshed venues · tap for details'
                : 'Local picks & usual weekly nights · tap for details',
            style: Theme.of(context).textTheme.bodySmall,
          ),
          const SizedBox(height: 12),
          for (var day = 0; day < 7; day++)
            Builder(
              builder: (context) {
                final date = monday.add(Duration(days: day));
                final rows = guideRows(guide, date)
                    .where(
                      (r) => _category == 'All' || r['category'] == _category,
                    )
                    .toList();
                final today = communityDate(date) == communityDate(now);
                return _DayCard(
                  date: date,
                  today: today,
                  rows: rows,
                  onVenue: widget.onVenue,
                );
              },
            ),
          if (_category != 'Nightlife') ...[
            const SizedBox(height: 8),
            Text(
              'Hostels & surf stays',
              style: Theme.of(
                context,
              ).textTheme.titleMedium?.copyWith(fontWeight: FontWeight.w700),
            ),
            const Text(
              'Browse places to stay. Confirm availability and guest access directly.',
            ),
            for (final venue in (guide['venues'] as List).where(
              (v) => v['category'] == 'Hostel',
            ))
              _VenueRow(
                key: ValueKey('stay-${venue['id']}'),
                row: Map<String, dynamic>.from(venue as Map),
                onVenue: widget.onVenue,
              ),
          ],
          if (unscheduled.isNotEmpty) ...[
            const SizedBox(height: 8),
            Text(
              'Check the current programme',
              style: Theme.of(
                context,
              ).textTheme.titleMedium?.copyWith(fontWeight: FontWeight.w700),
            ),
            const SizedBox(height: 6),
            const Text(
              'No fixed weekly night confirmed yet.',
              style: TextStyle(fontSize: 14),
            ),
            const SizedBox(height: 8),
            for (final venue in unscheduled)
              _VenueRow(
                row: Map<String, dynamic>.from(venue as Map),
                onVenue: widget.onVenue,
              ),
          ],
          const SizedBox(height: 14),
          const Text(
            'Programmes can change. Confirm entry and the latest lineup with the venue.',
            style: TextStyle(fontSize: 12),
          ),
        ],
      ),
    );
  }
}

class _DayCard extends StatelessWidget {
  const _DayCard({
    required this.date,
    required this.today,
    required this.rows,
    required this.onVenue,
  });
  final DateTime date;
  final bool today;
  final List<CommunityJson> rows;
  final ValueChanged<CommunityJson> onVenue;
  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    final heading = Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          communityWeekdays[date.weekday - 1],
          style: TextStyle(
            fontSize: 16,
            fontWeight: FontWeight.w800,
            color: today ? scheme.primary : scheme.onSurface,
          ),
        ),
        const SizedBox(height: 3),
        Text(
          '${date.day} ${_months[date.month - 1]}${today ? ' · Today' : ''}',
          style: TextStyle(fontSize: 12, color: scheme.onSurfaceVariant),
        ),
      ],
    );
    final places = Column(
      children: [
        if (rows.isEmpty)
          const Align(
            alignment: Alignment.centerLeft,
            child: Padding(
              padding: EdgeInsets.symmetric(vertical: 12),
              child: Text(
                'No confirmed listing · check venue programmes',
                style: TextStyle(fontSize: 14),
              ),
            ),
          ),
        for (var i = 0; i < rows.length; i++) ...[
          if (i > 0)
            Divider(
              height: 1,
              color: scheme.outlineVariant.withValues(alpha: 0.5),
            ),
          _VenueRow(row: rows[i], onVenue: onVenue),
        ],
      ],
    );
    return Container(
      key: ValueKey('community-day-${date.weekday}'),
      margin: const EdgeInsets.only(bottom: 12),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: scheme.surfaceContainerLow,
        borderRadius: BorderRadius.circular(18),
        border: Border.all(
          color: today
              ? scheme.primary.withValues(alpha: 0.6)
              : scheme.outlineVariant,
        ),
      ),
      child: LayoutBuilder(
        builder: (context, constraints) => constraints.maxWidth >= 650
            ? Row(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  SizedBox(width: 112, child: heading),
                  const SizedBox(width: 14),
                  Expanded(child: places),
                ],
              )
            : Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [heading, const SizedBox(height: 8), places],
              ),
      ),
    );
  }
}

class _VenueRow extends StatelessWidget {
  const _VenueRow({super.key, required this.row, required this.onVenue});
  final CommunityJson row;
  final ValueChanged<CommunityJson> onVenue;
  @override
  Widget build(BuildContext context) {
    final dated = row['dated'] == true;
    final title = row['title'] as String?;
    final detail = title == null
        ? row['description'] as String
        : '$title · ${row['description']}';
    return InkWell(
      borderRadius: BorderRadius.circular(12),
      onTap: () => onVenue(row),
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 2, vertical: 12),
        child: Row(
          children: [
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    row['name'] as String,
                    style: const TextStyle(
                      fontSize: 16,
                      fontWeight: FontWeight.w700,
                    ),
                  ),
                  const SizedBox(height: 3),
                  Text(
                    detail,
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                    style: const TextStyle(fontSize: 14),
                  ),
                  const SizedBox(height: 3),
                  Text(
                    dated
                        ? 'Dated programme${row['lineup_state'] == 'delayed'
                              ? ' · check delayed'
                              : row['lineup_checked_at'] != null
                              ? ' · auto-updated'
                              : ''}'
                        : row['recommended'] == true
                        ? 'Local recommendation · confirm tonight'
                        : title != null
                        ? 'Usual weekly night'
                        : row['category'] == 'Hostel'
                        ? (row['stay_style'] as String? ?? 'Hostel')
                        : 'Check current programme',
                    style: TextStyle(
                      fontSize: 12,
                      color: Theme.of(context).colorScheme.primary,
                    ),
                  ),
                ],
              ),
            ),
            const SizedBox(width: 8),
            const Icon(Icons.info_outline, size: 18),
          ],
        ),
      ),
    );
  }
}
