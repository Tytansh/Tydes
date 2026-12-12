import 'package:flutter/foundation.dart';
import 'package:image_picker/image_picker.dart';
import 'native_video_upload_encoder.dart' deferred as encoder;

import '../network/media_content_type.dart';

export '../network/media_content_type.dart' show uploadVideoMaxSeconds;

/// Injected operations keep policy testable without encoding personal videos.
class VideoUploadPreparation {
  const VideoUploadPreparation({
    required this.native,
    required this.durationMilliseconds,
    required this.convert,
  });

  final bool native;
  final Future<double?> Function(XFile) durationMilliseconds;
  final Future<XFile?> Function(XFile, bool privateMessage) convert;

  Future<XFile> prepare(
    XFile source, {
    required int maxBytes,
    double maxSeconds = uploadVideoMaxSeconds,
    bool privateMessage = false,
  }) async {
    void checkDuration(double? duration) {
      if (duration == null || !duration.isFinite || duration <= 0) {
        throw StateError(
          'Could not read this video. Download the original from iCloud and try again.',
        );
      }
      if (duration > maxSeconds * 1000) {
        throw StateError(
          'Videos can be up to ${maxSeconds.floor()} seconds long. Trim this clip and try again.',
        );
      }
    }

    if (await source.length() <= 0) {
      throw StateError(
        'This video is empty. Download the original and try again.',
      );
    }
    if (!native) {
      if (!supportedVideoContainer(source.name, source.mimeType)) {
        throw StateError(
          'Choose an MP4, MOV or M4V video. Export other formats as H.264 MP4 first.',
        );
      }
      if (await source.length() > maxBytes) {
        throw StateError(
          'This video exceeds ${maxBytes ~/ 1048576} MB. Trim it or export a smaller copy.',
        );
      }
      return source; // No browser-side codec relabeling or pretend conversion.
    }

    // Always normalize native clips, including small MOV/HEVC/ProRes sources.
    // Size alone cannot prove that the source has a compatible container.
    checkDuration(await durationMilliseconds(source));
    final converted = await convert(source, privateMessage);
    if (converted == null ||
        !supportedVideoContainer(converted.name, converted.mimeType)) {
      throw StateError(
        'Could not prepare this video. Export it as H.264 MP4 and try again.',
      );
    }
    final bytes = await converted.length();
    if (bytes <= 0 || bytes > maxBytes) {
      throw StateError(
        'The prepared video exceeds ${maxBytes ~/ 1048576} MB or could not be read. Try a shorter clip.',
      );
    }
    checkDuration(await durationMilliseconds(converted));
    return converted;
  }
}

Future<XFile> prepareVideoUpload(
  XFile source, {
  required int maxBytes,
  double maxSeconds = uploadVideoMaxSeconds,
  bool privateMessage = false,
}) =>
    VideoUploadPreparation(
      native: !kIsWeb,
      durationMilliseconds: (file) async {
        await encoder.loadLibrary();
        return encoder.videoDurationMilliseconds(file);
      },
      convert: (file, privateMessage) async {
        await encoder.loadLibrary();
        return encoder.convertVideo(file, privateMessage);
      },
    ).prepare(
      source,
      maxBytes: maxBytes,
      maxSeconds: maxSeconds,
      privateMessage: privateMessage,
    );
