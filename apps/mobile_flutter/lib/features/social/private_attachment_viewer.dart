import 'dart:async';
import 'package:flutter/material.dart';
import 'chat_media_widgets.dart' show ChatVideoViewer;
import 'post_media_zoom.dart';

class PrivateAttachmentViewer extends StatefulWidget {
  const PrivateAttachmentViewer({
    super.key,
    required this.access,
    required this.mediaType,
    required this.renewAccess,
    required this.isCurrent,
  });
  final Future<Map<String, dynamic>> access;
  final String mediaType;
  final Future<Map<String, dynamic>> Function() renewAccess;
  final bool Function() isCurrent;

  @override
  State<PrivateAttachmentViewer> createState() =>
      PrivateAttachmentViewerState();
}

class PrivateAttachmentViewerState extends State<PrivateAttachmentViewer> {
  late Future<Map<String, dynamic>> _access = widget.access;

  void _retry() {
    if (!widget.isCurrent()) return;
    final request = Future<Map<String, dynamic>>.sync(widget.renewAccess);
    unawaited(request.then<void>((_) {}, onError: (Object _, StackTrace _) {}));
    setState(() {
      _access = request;
    });
  }

  @override
  Widget build(BuildContext context) => FutureBuilder<Map<String, dynamic>>(
    future: _access,
    builder: (context, state) {
      if (!widget.isCurrent()) {
        return const Center(
          child: Text(
            'Your conversation changed.',
            style: TextStyle(color: Colors.white70),
          ),
        );
      }
      if (state.hasError) {
        return Center(
          child: TextButton.icon(
            style: TextButton.styleFrom(foregroundColor: Colors.white),
            onPressed: _retry,
            icon: const Icon(Icons.refresh),
            label: const Text('Reload attachment'),
          ),
        );
      }
      if (!state.hasData || state.connectionState == ConnectionState.waiting) {
        return const Center(
          child: CircularProgressIndicator(
            strokeWidth: 2,
            color: Colors.white70,
          ),
        );
      }
      final access = state.data!;
      if (widget.mediaType == 'video') {
        return ChatVideoViewer(
          url: access['url'] as String,
          fallbackUrl: access['fallback_url'] as String?,
          posterUrl: access['thumbnail_url'] as String?,
          renewAccess: widget.renewAccess,
        );
      }
      return PostMediaZoom(
        child: Image.network(
          access['url'] as String,
          fit: BoxFit.contain,
          cacheWidth: 2048,
          frameBuilder: (context, child, frame, synchronous) =>
              synchronous || frame != null
              ? child
              : const Center(
                  child: CircularProgressIndicator(
                    strokeWidth: 2,
                    color: Colors.white70,
                  ),
                ),
          errorBuilder: (_, _, _) => const Center(
            child: Text(
              'Photo unavailable. Close and reopen to retry.',
              style: TextStyle(color: Colors.white70),
            ),
          ),
        ),
      );
    },
  );
}
