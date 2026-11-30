import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../core/network/surf_repository.dart';

Future<void> toggleFavoriteSpot(
  BuildContext context,
  WidgetRef ref,
  String spotId,
) async {
  final revision = ref.read(accountSessionRevisionProvider);
  try {
    await ref.read(favoriteSpotIdsProvider.notifier).toggle(spotId);
  } catch (_) {
    if (context.mounted &&
        ref.read(accountSessionRevisionProvider) == revision) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(
          content: Text('Could not save this spot change. Please try again.'),
        ),
      );
    }
  }
}
