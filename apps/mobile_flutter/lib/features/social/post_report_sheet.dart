import 'package:flutter/material.dart';

Future<String?> showPostReportReasons(
  BuildContext context,
  String authorName,
) => showModalBottomSheet<String>(
  context: context,
  isScrollControlled: true,
  backgroundColor: Colors.transparent,
  builder: (_) =>
      SingleChildScrollView(child: _ReportReasonSheet(authorName: authorName)),
);

class _ReportReasonSheet extends StatelessWidget {
  const _ReportReasonSheet({required this.authorName});

  final String authorName;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return SafeArea(
      top: false,
      child: Container(
        padding: const EdgeInsets.fromLTRB(20, 12, 20, 24),
        decoration: BoxDecoration(
          color: theme.scaffoldBackgroundColor,
          borderRadius: const BorderRadius.vertical(top: Radius.circular(30)),
        ),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Center(
              child: Container(
                width: 42,
                height: 4,
                decoration: BoxDecoration(
                  color: theme.colorScheme.outlineVariant,
                  borderRadius: BorderRadius.circular(99),
                ),
              ),
            ),
            const SizedBox(height: 18),
            Text('Report post', style: theme.textTheme.headlineSmall),
            const SizedBox(height: 8),
            Text('Tell us what is wrong with $authorName’s post.'),
            const SizedBox(height: 12),
            for (final reason in const [
              'Spam or scam',
              'Harassment or hate',
              'Nudity or sexual content',
              'Dangerous event or sexual services',
            ])
              ListTile(
                contentPadding: EdgeInsets.zero,
                title: Text(reason),
                trailing: const Icon(Icons.chevron_right_rounded),
                onTap: () => Navigator.of(context).pop(reason),
              ),
          ],
        ),
      ),
    );
  }
}
