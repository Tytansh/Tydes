import 'dart:async';
import 'dart:io';
import 'package:dio/dio.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:image_picker/image_picker.dart';
import 'package:video_player/video_player.dart';
import '../../core/media/native_hls_support.dart';
import '../../core/media/video_playback_sources.dart';
import '../../core/media/video_upload_preparation.dart'
    deferred as video_upload;
import '../../core/moderation/content_moderation.dart';
import '../../core/network/api_error_message.dart';
import '../../core/network/chat_media_models.dart';
import 'chat_media_api.dart';
import 'private_attachment_viewer.dart' deferred as private_viewer;
import '../home/home_page.dart' show meProvider;

final chatMediaPickerProvider = Provider<Future<XFile?> Function()>(
  (ref) =>
      () => ImagePicker().pickMedia(
        imageQuality: 78,
        maxWidth: 2048,
        maxHeight: 2048,
        requestFullMetadata: false,
      ),
);

/// One selected file stays local until Send. Failed sends retain both caption
/// and the acknowledged attachment ID, so retry never reuploads a ready file.
class ChatMessageComposer extends ConsumerStatefulWidget {
  const ChatMessageComposer({
    super.key,
    required this.ownerId,
    required this.conversationType,
    required this.conversationId,
    required this.controller,
    required this.onSend,
    this.hintText = 'Message...',
    this.onSent,
    this.attachmentsAllowed = true,
    this.maxLength = 1600,
  });
  final String ownerId, conversationType, conversationId, hintText;
  final TextEditingController controller;
  final Future<void> Function(String text, String? attachmentId) onSend;
  final VoidCallback? onSent;
  final bool attachmentsAllowed;
  final int maxLength;
  @override
  ConsumerState<ChatMessageComposer> createState() =>
      _ChatMessageComposerState();
}

class _ChatMessageComposerState extends ConsumerState<ChatMessageComposer> {
  XFile? _file;
  Uint8List? _photo;
  String? _type, _reservation, _error;
  ChatMediaAttachment? _ready;
  ChatMediaSession? _session;
  CancelToken? _cancel;
  double? _progress;
  bool _busy = false, _processing = false, _committing = false;
  int _generation = 0;

  String get _scope =>
      '${widget.ownerId}\u0000${widget.conversationType}\u0000${widget.conversationId}';
  Future<ChatMediaSession> _connected() async {
    if (_session != null) {
      await _session!.account.ensureCurrent();
      return _session!;
    }
    final scope = _scope;
    final session = await ref
        .read(chatMediaApiProvider)
        .session(
          widget.ownerId,
          widget.conversationType,
          widget.conversationId,
        );
    if (!mounted || scope != _scope) {
      throw StateError('Your conversation changed. Reopen it to continue.');
    }
    return _session = session;
  }

  void _clear({bool cleanup = true}) {
    _generation++;
    _cancel?.cancel();
    final reservation = _reservation;
    if (cleanup && reservation != null && !_committing) {
      unawaited(_session?.cancel(reservation).catchError((Object _) {}));
    }
    _file = null;
    _photo = null;
    _type = null;
    _reservation = null;
    _ready = null;
    _error = null;
    _progress = null;
    _processing = false;
    _busy = false;
    _committing = false;
  }

  void _cancelUpload() {
    if (_committing) return;
    _generation++;
    _cancel?.cancel();
    final reservation = _reservation;
    if (reservation != null) {
      unawaited(_session?.cancel(reservation).catchError((Object _) {}));
    }
    _reservation = null;
    _ready = null;
    _busy = false;
    _processing = false;
    _progress = null;
    _error = 'Upload canceled. Your file and caption are still here.';
  }

  @override
  void didUpdateWidget(covariant ChatMessageComposer old) {
    super.didUpdateWidget(old);
    if (old.ownerId != widget.ownerId ||
        old.conversationId != widget.conversationId ||
        old.conversationType != widget.conversationType) {
      _clear();
      _session = null;
      widget.controller.clear();
    }
  }

  @override
  void dispose() {
    _clear();
    super.dispose();
  }

  Future<void> _pick() async {
    if (_busy) return;
    if (!widget.attachmentsAllowed) {
      setState(
        () => _error =
            'Both people must accept this conversation before sending photos or videos.',
      );
      return;
    }
    final generation = ++_generation;
    try {
      final caps = await (await _connected()).capabilities();
      if (!mounted || generation != _generation) return;
      if (!caps.enabled) {
        throw StateError(
          caps.reason ?? 'Private photos and videos are coming soon.',
        );
      }
      var picked = await ref.read(chatMediaPickerProvider)();
      if (picked == null || !mounted || generation != _generation) return;
      final name = picked.name.toLowerCase();
      final video =
          picked.mimeType?.startsWith('video/') == true ||
          RegExp(r'\.(mp4|mov|m4v|webm|avi|mkv|3gp)$').hasMatch(name);
      if (!(video ? caps.videosEnabled : caps.photosEnabled)) {
        throw StateError(
          video
              ? 'Private videos are not available yet. Photos are available.'
              : 'Private photos are not available yet.',
        );
      }
      if (video) {
        setState(() {
          _busy = true;
          _error = null;
        });
        await video_upload.loadLibrary();
        if (!mounted || generation != _generation) return;
        picked = await video_upload.prepareVideoUpload(
          picked,
          maxBytes: caps.videoMaxBytes,
          maxSeconds: caps.videoMaxSeconds,
          privateMessage: true,
        );
        if (!mounted || generation != _generation) return;
      }
      final length = await picked.length();
      final limit = video ? caps.videoMaxBytes : caps.photoMaxBytes;
      if (length <= 0 || length > limit) {
        throw StateError(
          'Choose a ${video ? 'video' : 'photo'} under ${(limit / 1048576).floor()} MB.',
        );
      }
      if (video) {
        final controller = kIsWeb
            ? VideoPlayerController.networkUrl(Uri.parse(picked.path))
            : VideoPlayerController.file(File(picked.path));
        try {
          await controller.setVolume(0);
          await controller.initialize().timeout(const Duration(seconds: 20));
          if (controller.value.duration.inMilliseconds >
              caps.videoMaxSeconds * 1000) {
            throw StateError(
              'Videos can be up to ${caps.videoMaxSeconds.floor()} seconds long.',
            );
          }
        } finally {
          await controller.dispose();
        }
      }
      final photo = video ? null : await picked.readAsBytes();
      if (!mounted || generation != _generation) return;
      setState(() {
        _clear();
        _file = picked;
        _photo = photo;
        _type = video ? 'video' : 'photo';
      });
    } catch (error) {
      if (mounted && generation == _generation) {
        setState(() => _error = friendlyErrorMessage(error));
      }
    } finally {
      if (mounted && generation == _generation && _busy) {
        setState(() => _busy = false);
      }
    }
  }

  Future<void> _submit() async {
    if (_busy) return;
    final text = widget.controller.text.trim();
    if (text.isEmpty && _file == null) return;
    if (_file != null && !widget.attachmentsAllowed) {
      setState(
        () => _error = 'This conversation is not ready for private media.',
      );
      return;
    }
    if (text.length > widget.maxLength || hasBlockedContent(text)) {
      setState(
        () => _error = text.length > widget.maxLength
            ? 'Messages can be up to ${widget.maxLength} characters.'
            : contentBlockedMessage,
      );
      return;
    }
    final generation = _generation;
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      if (_file != null && _ready == null) {
        final session = await _connected();
        if (!mounted || generation != _generation) return;
        final cancellation = _cancel = CancelToken();
        ChatMediaAttachment ready;
        if (_processing && _reservation != null) {
          ready = await session.complete(_reservation!, _type!, cancellation);
        } else {
          ready = await session.upload(
            _file!,
            _type!,
            cancellation: cancellation,
            onReservation: (id) {
              if (!mounted || generation != _generation) {
                unawaited(session.cancel(id).catchError((Object _) {}));
              } else {
                _reservation = id;
              }
            },
            onProgress: (progress) {
              if (mounted && generation == _generation) {
                setState(() {
                  _progress = progress;
                  _processing = progress == null;
                });
              }
            },
          );
        }
        if (!mounted || generation != _generation) return;
        _ready = ready;
      }
      if (!mounted || generation != _generation) return;
      setState(() => _committing = true);
      await widget.onSend(text, _ready?.id);
      if (!mounted || generation != _generation) return;
      if (widget.controller.text.trim() == text) widget.controller.clear();
      setState(() => _clear(cleanup: false));
      widget.onSent?.call();
    } catch (error) {
      if (mounted &&
          generation == _generation &&
          !(error is DioException && CancelToken.isCancel(error))) {
        setState(
          () => _error = 'Message not sent. ${friendlyErrorMessage(error)}',
        );
      }
    } finally {
      if (mounted && generation == _generation) {
        setState(() {
          _busy = false;
          _committing = false;
        });
      }
    }
  }

  @override
  Widget build(BuildContext context) => SafeArea(
    top: false,
    child: Padding(
      padding: const EdgeInsets.fromLTRB(14, 8, 14, 12),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          if (_file != null)
            Padding(
              padding: const EdgeInsets.only(bottom: 8),
              child: Row(
                children: [
                  ClipRRect(
                    borderRadius: BorderRadius.circular(12),
                    child: ColoredBox(
                      color: Colors.black,
                      child: SizedBox(
                        width: 64,
                        height: 64,
                        child: _photo != null
                            ? Image.memory(
                                _photo!,
                                fit: BoxFit.contain,
                                cacheWidth: 256,
                              )
                            : const ColoredBox(
                                color: Colors.black,
                                child: Icon(
                                  Icons.videocam,
                                  color: Colors.white,
                                ),
                              ),
                      ),
                    ),
                  ),
                  const SizedBox(width: 10),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          _type == 'video'
                              ? 'Video attached'
                              : 'Photo attached',
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                        ),
                        if (_busy && !_committing) ...[
                          Text(
                            _processing
                                ? 'Processing video…'
                                : 'Uploading ${((_progress ?? 0) * 100).round()}%',
                          ),
                          LinearProgressIndicator(
                            value: _processing ? null : _progress,
                          ),
                        ],
                      ],
                    ),
                  ),
                  IconButton(
                    tooltip: _busy ? 'Cancel upload' : 'Remove attachment',
                    onPressed: _committing
                        ? null
                        : () {
                            if (_committing) return;
                            setState(() {
                              if (_busy) {
                                _cancelUpload();
                              } else {
                                _clear();
                              }
                            });
                          },
                    icon: const Icon(Icons.close),
                  ),
                ],
              ),
            ),
          if (_error != null)
            Row(
              children: [
                Expanded(
                  child: Text(
                    _error!,
                    style: TextStyle(
                      color: Theme.of(context).colorScheme.error,
                    ),
                  ),
                ),
                if (!_busy &&
                    (_file != null || widget.controller.text.trim().isNotEmpty))
                  TextButton(onPressed: _submit, child: const Text('Retry')),
              ],
            ),
          Row(
            crossAxisAlignment: CrossAxisAlignment.end,
            children: [
              IconButton(
                tooltip: 'Add photo or video',
                onPressed: _busy ? null : _pick,
                icon: const Icon(Icons.add_circle_outline),
              ),
              Expanded(
                child: TextField(
                  key: const ValueKey('dm-message-input'),
                  controller: widget.controller,
                  minLines: 1,
                  maxLines: 4,
                  maxLength: widget.maxLength,
                  textInputAction: TextInputAction.send,
                  onSubmitted: (_) => _submit(),
                  decoration: InputDecoration(
                    hintText: widget.hintText,
                    counterText: '',
                    filled: true,
                    fillColor: Theme.of(context).cardColor,
                    border: OutlineInputBorder(
                      borderRadius: BorderRadius.circular(24),
                      borderSide: BorderSide.none,
                    ),
                  ),
                ),
              ),
              const SizedBox(width: 8),
              FilledButton(
                key: const ValueKey('dm-send-message'),
                onPressed: _busy ? null : _submit,
                style: FilledButton.styleFrom(
                  minimumSize: const Size(46, 46),
                  padding: EdgeInsets.zero,
                  shape: const CircleBorder(),
                ),
                child: _busy
                    ? const SizedBox.square(
                        dimension: 20,
                        child: CircularProgressIndicator(strokeWidth: 2),
                      )
                    : const Icon(Icons.arrow_upward_rounded),
              ),
            ],
          ),
        ],
      ),
    ),
  );
}

class ChatMediaBubble extends ConsumerStatefulWidget {
  const ChatMediaBubble({
    super.key,
    required this.attachment,
    required this.ownerId,
    required this.conversationType,
    required this.conversationId,
  });
  final ChatMediaAttachment attachment;
  final String ownerId, conversationType, conversationId;
  @override
  ConsumerState<ChatMediaBubble> createState() => _ChatMediaBubbleState();
}

class _ChatMediaBubbleState extends ConsumerState<ChatMediaBubble> {
  late Future<Map<String, dynamic>> _access;
  int _generation = 0;
  int _imageRevision = 0;
  bool _renewed = false;
  bool _openingViewer = false;
  String get _scope =>
      '${widget.ownerId}\u0000${widget.conversationType}\u0000${widget.conversationId}\u0000${widget.attachment.id}\u0000${widget.attachment.mediaType}';

  Future<Map<String, dynamic>> _load({bool forceRefresh = false}) async {
    final owner = widget.ownerId;
    final type = widget.conversationType;
    final conversation = widget.conversationId;
    final attachment = widget.attachment.id;
    return ref
        .read(chatMediaApiProvider)
        .resolveAccess(
          owner,
          type,
          conversation,
          attachment,
          forceRefresh: forceRefresh,
        );
  }

  Future<Map<String, dynamic>> _builderAccess({bool forceRefresh = false}) {
    final generation = _generation;
    final access = _load(forceRefresh: forceRefresh).then((data) {
      if (forceRefresh && mounted && generation == _generation) {
        // A new lease can have the same URL when signed twice in one second.
        // Re-resolve a failed Image stream once the renewal has completed.
        _imageRevision++;
      }
      return data;
    });
    // A renewal can fail before the next frame attaches FutureBuilder. Observe
    // that error immediately, while preserving the original future so the
    // builder still receives it and renders its explicit retry state.
    unawaited(access.then<void>((_) {}, onError: (Object _, StackTrace _) {}));
    return access;
  }

  @override
  void initState() {
    super.initState();
    _access = _builderAccess();
  }

  @override
  void didUpdateWidget(covariant ChatMediaBubble old) {
    super.didUpdateWidget(old);
    if (old.ownerId != widget.ownerId ||
        old.conversationId != widget.conversationId ||
        old.conversationType != widget.conversationType ||
        old.attachment.id != widget.attachment.id ||
        old.attachment.mediaType != widget.attachment.mediaType) {
      _generation++;
      _renewed = false;
      _openingViewer = false;
      _access = _builderAccess();
    }
  }

  void _refresh({bool resetRenewal = true}) {
    if (!mounted) return;
    setState(() {
      _generation++;
      if (resetRenewal) _renewed = false;
      _access = _builderAccess(forceRefresh: true);
    });
  }

  Future<void> _open() async {
    if (_openingViewer) return;
    _openingViewer = true;
    final openingScope = _scope;
    final openingGeneration = _generation;
    try {
      final generation = openingGeneration;
      final scope = _scope;
      final owner = widget.ownerId;
      final mediaType = widget.attachment.mediaType;
      // Open the viewer immediately; keep private access validation asynchronous
      // inside it instead of making the tap wait for a refreshed lease.
      final access = _load();
      final viewerCode = private_viewer.loadLibrary();
      unawaited(
        viewerCode.then<void>((_) {}, onError: (Object _, StackTrace _) {}),
      );
      unawaited(
        access.then<void>((_) {}, onError: (Object _, StackTrace _) {}),
      );
      Future<Map<String, dynamic>> renewAccess() {
        if (!mounted || generation != _generation || scope != _scope) {
          throw StateError('Your conversation changed.');
        }
        return _load(forceRefresh: true);
      }

      await showDialog<void>(
        context: context,
        useSafeArea: false,
        barrierColor: Colors.black,
        builder: (_) => Consumer(
          builder: (context, ref, _) {
            final account = ref.watch(meProvider);
            final unavailable =
                account.isLoading ||
                account.hasError ||
                account.valueOrNull?.id != owner;
            return Dialog.fullscreen(
              backgroundColor: Colors.black,
              child: SafeArea(
                child: Stack(
                  fit: StackFit.expand,
                  children: [
                    if (unavailable)
                      const Center(
                        child: Text(
                          'Your account changed. Reopen this attachment.',
                          style: TextStyle(color: Colors.white70),
                        ),
                      )
                    else
                      FutureBuilder<void>(
                        future: viewerCode,
                        builder: (context, code) {
                          if (code.hasError) {
                            return const Center(
                              child: Text(
                                'Viewer could not load. Close and reopen to retry.',
                                style: TextStyle(color: Colors.white70),
                              ),
                            );
                          }
                          if (code.connectionState != ConnectionState.done) {
                            return const Center(
                              child: CircularProgressIndicator(
                                strokeWidth: 2,
                                color: Colors.white70,
                              ),
                            );
                          }
                          return private_viewer.PrivateAttachmentViewer(
                            access: access,
                            mediaType: mediaType,
                            renewAccess: renewAccess,
                            isCurrent: () =>
                                mounted &&
                                generation == _generation &&
                                scope == _scope,
                          );
                        },
                      ),
                    Positioned(
                      right: 4,
                      top: 4,
                      child: IconButton(
                        tooltip: 'Close media',
                        color: Colors.white,
                        onPressed: () => Navigator.of(context).pop(),
                        icon: const Icon(Icons.close),
                      ),
                    ),
                  ],
                ),
              ),
            );
          },
        ),
      );
    } catch (_) {
      if (mounted &&
          openingScope == _scope &&
          openingGeneration == _generation) {
        _refresh();
      }
    } finally {
      if (openingScope == _scope) _openingViewer = false;
    }
  }

  @override
  Widget build(BuildContext context) {
    final account = ref.watch(meProvider);
    if (account.isLoading ||
        account.hasError ||
        account.valueOrNull?.id != widget.ownerId) {
      return const _CompactPrivateMediaFrame(
        child: Center(
          child: Text(
            'Checking private media access…',
            style: TextStyle(color: Colors.white70),
          ),
        ),
      );
    }
    return _CompactPrivateMediaFrame(
      child: FutureBuilder<Map<String, dynamic>>(
        // Retain the decoded image while renewing a URL in the same private
        // context, but never carry it to another account/thread/attachment.
        key: ValueKey(_scope),
        future: _access,
        builder: (context, state) {
          if (state.hasError &&
              state.connectionState != ConnectionState.waiting) {
            return Center(
              child: TextButton.icon(
                style: TextButton.styleFrom(foregroundColor: Colors.white),
                onPressed: _refresh,
                icon: const Icon(Icons.refresh),
                label: const Text('Reload attachment'),
              ),
            );
          }
          if (!state.hasData) {
            return const Center(
              child: CircularProgressIndicator(
                strokeWidth: 2,
                color: Colors.white70,
              ),
            );
          }
          final data = state.data!;
          final thumbnail = data['thumbnail_url'] as String?;
          final video = widget.attachment.mediaType == 'video';
          return InkWell(
            onTap: _open,
            child: ClipRRect(
              borderRadius: BorderRadius.circular(14),
              child: Stack(
                fit: StackFit.expand,
                children: [
                  if (!video || thumbnail != null)
                    Image.network(
                      thumbnail ?? data['url'] as String,
                      key: ValueKey((_scope, _imageRevision)),
                      headers: !kIsWeb && video
                          ? const {'Referer': 'https://tydes.io/'}
                          : null,
                      fit: BoxFit.contain,
                      cacheWidth: 840,
                      gaplessPlayback: true,
                      frameBuilder: _privateImageFrame,
                      errorBuilder: (_, _, _) {
                        if (!_renewed) {
                          _renewed = true;
                          final generation = _generation;
                          final scope = _scope;
                          WidgetsBinding.instance.addPostFrameCallback((_) {
                            if (mounted &&
                                generation == _generation &&
                                scope == _scope) {
                              _refresh(resetRenewal: false);
                            }
                          });
                          return const Center(
                            child: CircularProgressIndicator(
                              strokeWidth: 2,
                              color: Colors.white70,
                            ),
                          );
                        }
                        return Center(
                          child: TextButton.icon(
                            style: TextButton.styleFrom(
                              foregroundColor: Colors.white,
                            ),
                            onPressed: _refresh,
                            icon: const Icon(Icons.refresh),
                            label: const Text('Reload attachment'),
                          ),
                        );
                      },
                    )
                  else
                    const ColoredBox(color: Colors.black),
                  if (video)
                    const Center(
                      child: Icon(
                        Icons.play_circle_fill,
                        color: Colors.white,
                        size: 48,
                      ),
                    ),
                ],
              ),
            ),
          );
        },
      ),
    );
  }
}

/// Keep chat attachments compact in a portrait stage without cropping media.
/// This owns no URLs/cache: access remains scoped to the enclosing bubble.
class _CompactPrivateMediaFrame extends StatelessWidget {
  const _CompactPrivateMediaFrame({required this.child});
  final Widget child;

  @override
  Widget build(BuildContext context) => LayoutBuilder(
    builder: (context, constraints) {
      const ratio = 9 / 16;
      final heightLimit = constraints.hasBoundedHeight
          ? constraints.maxHeight.clamp(0.0, 320.0)
          : 320.0;
      final width = constraints.maxWidth.clamp(0.0, heightLimit * ratio);
      return Align(
        widthFactor: 1,
        heightFactor: 1,
        child: ClipRRect(
          borderRadius: BorderRadius.circular(14),
          child: ColoredBox(
            color: Colors.black,
            child: SizedBox(width: width, height: width / ratio, child: child),
          ),
        ),
      );
    },
  );
}

Widget _privateImageFrame(
  BuildContext context,
  Widget child,
  int? frame,
  bool synchronous,
) => synchronous || frame != null
    ? child
    : const Center(
        child: CircularProgressIndicator(strokeWidth: 2, color: Colors.white70),
      );

/// Chat videos never autoplay. Explicit play is muted; leaving/covering the
/// viewer immediately pauses/mutes, including late initialization/play calls.
class ChatVideoViewer extends StatefulWidget {
  const ChatVideoViewer({
    super.key,
    required this.url,
    this.fallbackUrl,
    this.posterUrl,
    this.renewAccess,
  });
  final String url;
  final String? fallbackUrl;
  final String? posterUrl;
  final Future<Map<String, dynamic>> Function()? renewAccess;
  @override
  State<ChatVideoViewer> createState() => _ChatVideoViewerState();
}

class _ChatVideoViewerState extends State<ChatVideoViewer>
    with WidgetsBindingObserver {
  VideoPlayerController? _controller;
  bool _foreground = true, _visible = true, _failed = false, _fallback = false;
  bool _lastPlaying = false;
  double _lastVolume = 0;
  bool _renewedLease = false;
  String? _renewedUrl, _renewedFallback;
  int _generation = 0;
  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    _load();
  }

  Future<void> _load() async {
    final generation = ++_generation;
    final url = _renewedUrl ?? widget.url;
    final fallbackUrl = _renewedUrl == null
        ? widget.fallbackUrl
        : _renewedFallback;
    final source = videoPlaybackSources(
      url: url,
      fallbackUrl: fallbackUrl,
      isWeb: kIsWeb,
      supportsNativeHls: kIsWeb && nativeHlsPlaybackSupported(),
    );
    final controller = VideoPlayerController.networkUrl(
      Uri.parse(_fallback ? fallbackUrl! : source.primary),
      // Native players do not have a browser page to supply the public-site
      // referrer required by the private CDN's direct-file protection.
      httpHeaders: kIsWeb ? const {} : const {'Referer': 'https://tydes.io/'},
    );
    _controller = controller;
    try {
      await controller.setVolume(0);
      await controller.initialize().timeout(const Duration(seconds: 20));
      if (!mounted || generation != _generation) return;
      _lastPlaying = controller.value.isPlaying;
      _lastVolume = controller.value.volume;
      controller.addListener(_changed);
      setState(() {});
    } catch (_) {
      if (!mounted || generation != _generation) return;
      if (identical(_controller, controller)) _controller = null;
      // Native player teardown can itself wait for platform creation. Do not
      // leave the attachment spinner blocked behind that cleanup.
      unawaited(controller.dispose().catchError((Object _) {}));
      if (!_fallback && fallbackUrl != null && fallbackUrl != source.primary) {
        _fallback = true;
        _load();
      } else if (!_renewedLease && widget.renewAccess != null) {
        _renewedLease = true;
        try {
          final access = await widget.renewAccess!();
          if (!mounted || generation != _generation) return;
          _renewedUrl = access['url'] as String;
          _renewedFallback = access['fallback_url'] as String?;
          _fallback = false;
          _load();
        } catch (_) {
          if (mounted && generation == _generation) {
            setState(() => _failed = true);
          }
        }
      } else {
        setState(() => _failed = true);
      }
    }
  }

  void _changed() {
    final controller = _controller;
    if (!mounted || controller == null) return;
    final value = controller.value;
    if (value.hasError) {
      if (!_failed) {
        setState(() => _failed = true);
        _silence();
      }
      return;
    }
    // Chat has no progress counter to repaint. Position/buffer updates should
    // not rebuild the entire private video viewer on every playback tick.
    if (_lastPlaying == value.isPlaying && _lastVolume == value.volume) return;
    _lastPlaying = value.isPlaying;
    _lastVolume = value.volume;
    setState(() {});
  }

  void _silence() {
    final c = _controller;
    if (c != null) {
      unawaited(c.setVolume(0).catchError((Object _) {}));
      unawaited(c.pause().catchError((Object _) {}));
    }
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    _visible = ModalRoute.of(context)?.isCurrent ?? true;
    if (!_visible) _silence();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    _foreground = state == AppLifecycleState.resumed;
    if (!_foreground) _silence();
  }

  @override
  void dispose() {
    _generation++;
    WidgetsBinding.instance.removeObserver(this);
    _controller?.removeListener(_changed);
    _silence();
    _controller?.dispose();
    super.dispose();
  }

  Future<void> _play() async {
    final c = _controller;
    final generation = _generation;
    if (c == null || !c.value.isInitialized || !_foreground || !_visible) {
      return;
    }
    try {
      if (c.value.isPlaying) {
        _silence();
      } else {
        await c.setVolume(0);
        if (!mounted ||
            generation != _generation ||
            !_foreground ||
            !_visible) {
          return;
        }
        await c.play();
        if (!mounted ||
            generation != _generation ||
            !_foreground ||
            !_visible) {
          _silence();
        }
      }
    } catch (_) {
      if (mounted) setState(() => _failed = true);
    }
  }

  @override
  Widget build(BuildContext context) {
    final c = _controller;
    if (_failed) {
      return const Center(
        child: Text('Video unavailable. Close and reopen to retry.'),
      );
    }
    if (c == null || !c.value.isInitialized) {
      return Stack(
        fit: StackFit.expand,
        children: [
          if (widget.posterUrl != null)
            Image.network(
              widget.posterUrl!,
              headers: kIsWeb ? null : const {'Referer': 'https://tydes.io/'},
              fit: BoxFit.contain,
              cacheWidth: 840,
              gaplessPlayback: true,
              errorBuilder: (_, _, _) => const SizedBox.shrink(),
            ),
          const Center(
            child: CircularProgressIndicator(
              strokeWidth: 2,
              color: Colors.white70,
            ),
          ),
        ],
      );
    }
    return Stack(
      fit: StackFit.expand,
      children: [
        Center(
          child: AspectRatio(
            aspectRatio: c.value.aspectRatio,
            child: VideoPlayer(c),
          ),
        ),
        Center(
          child: IconButton(
            tooltip: c.value.isPlaying ? 'Pause video' : 'Play video',
            onPressed: _play,
            iconSize: 48,
            icon: Icon(
              c.value.isPlaying ? Icons.pause_circle : Icons.play_circle,
              color: Colors.white,
            ),
          ),
        ),
        Positioned(
          left: 8,
          bottom: 8,
          child: IconButton(
            tooltip: 'Toggle video sound',
            onPressed: () {
              if (_foreground && _visible && c.value.isPlaying) {
                c.setVolume(c.value.volume == 0 ? 1 : 0);
              }
            },
            icon: Icon(
              c.value.volume == 0 ? Icons.volume_off : Icons.volume_up,
              color: Colors.white,
            ),
          ),
        ),
      ],
    );
  }
}
