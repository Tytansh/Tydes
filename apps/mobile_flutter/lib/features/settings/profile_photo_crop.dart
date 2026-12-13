import 'dart:math' as math;
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:image/image.dart' as image_tools;

/// The crop is baked into a new JPEG; no original camera file is overwritten.
class ProfilePhotoCropPage extends StatefulWidget {
  const ProfilePhotoCropPage({
    super.key,
    required this.bytes,
    required this.cover,
  });
  final Uint8List bytes;
  final bool cover;

  @override
  State<ProfilePhotoCropPage> createState() => _ProfilePhotoCropPageState();
}

class _ProfilePhotoCropPageState extends State<ProfilePhotoCropPage> {
  final _transform = TransformationController();
  image_tools.Image? _image;
  Uint8List? _preview;
  String? _error;
  bool _saving = false;
  Size? _viewport;
  Size _base = Size.zero;

  @override
  void initState() {
    super.initState();
    _decode();
  }

  Future<void> _decode() async {
    try {
      if (widget.bytes.length > 15 * 1024 * 1024) {
        throw StateError('Choose a photo under 15 MB.');
      }
      final decoder = image_tools.findDecoderForData(widget.bytes);
      final info = decoder?.startDecode(widget.bytes);
      if (info == null ||
          info.width <= 0 ||
          info.height <= 0 ||
          info.width > 8192 ||
          info.height > 8192 ||
          info.width * info.height > 32000000) {
        throw StateError(
          'Choose a JPEG, PNG or WebP photo up to 32 megapixels.',
        );
      }
      final decoded = decoder!.decodeFrame(0);
      if (decoded == null) {
        throw StateError('Could not read this photo. Try another image.');
      }
      var oriented = image_tools.bakeOrientation(decoded);
      // Profile images are public. Retain the chosen pixels, not camera GPS,
      // author or other EXIF/text metadata from the original selection.
      oriented.exif = image_tools.ExifData();
      oriented.textData = null;
      if (math.max(oriented.width, oriented.height) > 2400) {
        oriented = oriented.width >= oriented.height
            ? image_tools.copyResize(oriented, width: 2400)
            : image_tools.copyResize(oriented, height: 2400);
      }
      final preview = Uint8List.fromList(
        image_tools.encodeJpg(oriented, quality: 90),
      );
      if (mounted) {
        setState(() {
          _image = oriented;
          _preview = preview;
        });
      }
    } catch (error) {
      if (mounted) {
        setState(
          () => _error = error is StateError
              ? error.message
              : 'Could not open this photo. Choose a JPEG, PNG or WebP image.',
        );
      }
    }
  }

  void _reset(Size viewport) {
    final image = _image!;
    _viewport = viewport;
    final fit = math.max(
      viewport.width / image.width,
      viewport.height / image.height,
    );
    _base = Size(image.width * fit, image.height * fit);
    _transform.value = Matrix4.translationValues(
      (viewport.width - _base.width) / 2,
      (viewport.height - _base.height) / 2,
      0,
    );
  }

  Future<void> _save() async {
    if (_saving || _image == null || _viewport == null) return;
    setState(() => _saving = true);
    try {
      final source = _image!;
      final viewport = _viewport!;
      final matrix = _transform.value;
      final scale = matrix.getMaxScaleOnAxis();
      final translation = matrix.getTranslation();
      final x = (-translation.x / scale / _base.width * source.width)
          .round()
          .clamp(0, source.width - 1);
      final y = (-translation.y / scale / _base.height * source.height)
          .round()
          .clamp(0, source.height - 1);
      final width = (viewport.width / scale / _base.width * source.width)
          .round()
          .clamp(1, source.width - x);
      final height = (viewport.height / scale / _base.height * source.height)
          .round()
          .clamp(1, source.height - y);
      final crop = image_tools.copyCrop(
        source,
        x: x,
        y: y,
        width: width,
        height: height,
      );
      final output = image_tools.copyResize(
        crop,
        width: widget.cover ? 1600 : 500,
        height: widget.cover ? 600 : 500,
      );
      final bytes = Uint8List.fromList(
        image_tools.encodeJpg(output, quality: 84),
      );
      if (mounted) Navigator.of(context).pop(bytes);
    } catch (_) {
      if (mounted) {
        setState(() {
          _saving = false;
          _error = 'Could not save this crop. Please try again.';
        });
      }
    }
  }

  @override
  void dispose() {
    _transform.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: Text(
        widget.cover ? 'Adjust background photo' : 'Adjust profile picture',
      ),
      actions: [
        TextButton(
          onPressed: _image == null || _saving ? null : _save,
          child: Text(_saving ? 'Saving…' : 'Use photo'),
        ),
      ],
    ),
    body: SafeArea(
      child: Column(
        children: [
          const Padding(
            padding: EdgeInsets.all(16),
            child: Text('Drag to reposition. Pinch or scroll to zoom.'),
          ),
          if (_error != null)
            Padding(padding: const EdgeInsets.all(16), child: Text(_error!)),
          Expanded(
            child: _preview == null
                ? Center(
                    child: _error == null
                        ? const CircularProgressIndicator()
                        : const Icon(Icons.image_not_supported_outlined),
                  )
                : LayoutBuilder(
                    builder: (context, constraints) {
                      final ratio = widget.cover ? 8 / 3 : 1.0;
                      final width = math.min(
                        600.0,
                        math.min(
                          constraints.maxWidth - 32,
                          (constraints.maxHeight - 32) * ratio,
                        ),
                      );
                      final viewport = Size(width, width / ratio);
                      if (_viewport == null) {
                        _reset(viewport);
                      } else if (_viewport != viewport) {
                        WidgetsBinding.instance.addPostFrameCallback((_) {
                          if (mounted && _viewport != viewport) {
                            setState(() => _reset(viewport));
                          }
                        });
                      }
                      return Center(
                        child: SizedBox(
                          width: viewport.width,
                          height: viewport.height,
                          child: ClipRRect(
                            borderRadius: BorderRadius.circular(
                              widget.cover ? 12 : viewport.width / 2,
                            ),
                            child: ColoredBox(
                              color: Colors.black,
                              child: InteractiveViewer(
                                key: const ValueKey('profile-photo-crop'),
                                transformationController: _transform,
                                constrained: false,
                                alignment: Alignment.topLeft,
                                minScale: 1,
                                maxScale: 4,
                                child: SizedBox(
                                  width: _base.width,
                                  height: _base.height,
                                  child: Image.memory(
                                    _preview!,
                                    fit: BoxFit.fill,
                                  ),
                                ),
                              ),
                            ),
                          ),
                        ),
                      );
                    },
                  ),
          ),
          if (_image != null)
            Padding(
              padding: const EdgeInsets.all(12),
              child: TextButton.icon(
                onPressed: _saving
                    ? null
                    : () => setState(() => _reset(_viewport!)),
                icon: const Icon(Icons.refresh),
                label: const Text('Reset position'),
              ),
            ),
        ],
      ),
    ),
  );
}
