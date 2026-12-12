import 'package:image_picker/image_picker.dart';
import 'package:video_compress/video_compress.dart';

import '../network/media_content_type.dart';

Future<double?> videoDurationMilliseconds(XFile file) async =>
    (await VideoCompress.getMediaInfo(file.path)).duration;

Future<XFile?> convertVideo(XFile file, bool privateMessage) async {
  if (VideoCompress.isCompressing) {
    throw StateError(
      'Another video is being prepared. Please wait and try again.',
    );
  }
  final result = await VideoCompress.compressVideo(
    file.path,
    quality: privateMessage
        ? VideoQuality.Res1280x720Quality
        : VideoQuality.Res1920x1080Quality,
    deleteOrigin: false,
    includeAudio: true,
    frameRate: 30,
  );
  final path = result?.path;
  if (path == null || path.isEmpty || result?.isCancel == true) return null;
  return XFile(path, mimeType: videoContentType(path, null));
}
