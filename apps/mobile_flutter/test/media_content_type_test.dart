import 'package:flutter_test/flutter_test.dart';
import 'package:mobile_flutter/core/network/media_content_type.dart';

void main() {
  test(
    'known video containers override incorrect or generic picker labels',
    () {
      expect(
        videoContentType('CLIP.MOV', 'application/octet-stream'),
        'video/quicktime',
      );
      expect(videoContentType('clip.m4v', null), 'video/x-m4v');
      expect(videoContentType('clip.mp4', 'video/quicktime'), 'video/mp4');
      expect(
        videoContentType('clip.mov', ' VIDEO/MOV; charset=binary'),
        'video/quicktime',
      );
      expect(
        videoContentType('clip', ' VIDEO/MP4; charset=binary'),
        'video/mp4',
      );
      expect(videoContentType('clip', 'video/m4v'), 'video/x-m4v');
    },
  );

  test('unsupported containers are never silently relabeled MP4', () {
    for (final extension in ['avi', 'webm', 'mkv', '3gp']) {
      expect(supportedVideoContainer('clip.$extension', 'video/mp4'), isFalse);
      expect(videoContentType('clip.$extension', null), isNot('video/mp4'));
    }
    expect(
      supportedVideoContainer('unknown', 'application/octet-stream'),
      isFalse,
    );
    expect(supportedVideoContainer('unknown', null), isFalse);
    expect(supportedVideoContainer('clip.M4V', null), isTrue);
    expect(
      supportedVideoContainer('clip.MOV', 'application/octet-stream'),
      isTrue,
    );
  });
}
