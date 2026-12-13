import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:image/image.dart' deferred as image_tools;
import 'package:image_picker/image_picker.dart';
import 'package:path_provider/path_provider.dart';

import '../../core/network/api_models.dart';
import '../../core/network/surf_repository.dart';
import '../home/home_page.dart';
import '../social/social_profile.dart';
import 'settings_page.dart' show socialPostsProvider;
import 'profile_photo_crop.dart' deferred as photo_crop;

class EditProfileSheet extends ConsumerStatefulWidget {
  const EditProfileSheet({super.key, required this.profile});

  final UserProfile profile;

  @override
  ConsumerState<EditProfileSheet> createState() => _EditProfileSheetState();
}

class _EditProfileSheetState extends ConsumerState<EditProfileSheet> {
  late final TextEditingController _nameController;
  late final TextEditingController _handleController;
  late final TextEditingController _locationController;
  late final TextEditingController _bioController;
  final _imagePicker = ImagePicker();
  String _skill = 'intermediate';
  String? _handleError;
  XFile? _avatarImage;
  Uint8List? _avatarBytes;
  XFile? _coverImage;
  Uint8List? _coverBytes;
  bool _removeCover = false;
  bool _saving = false;

  @override
  void initState() {
    super.initState();
    _nameController = TextEditingController(text: widget.profile.displayName);
    _handleController = TextEditingController(text: widget.profile.handle);
    _locationController = TextEditingController(
      text: widget.profile.homeRegion,
    );
    _bioController = TextEditingController(text: widget.profile.bio);
    _skill = widget.profile.surfSkill;
    _handleController.addListener(() {
      if (_handleError != null) {
        setState(() => _handleError = null);
      }
    });
  }

  @override
  void dispose() {
    _nameController.dispose();
    _handleController.dispose();
    _locationController.dispose();
    _bioController.dispose();
    super.dispose();
  }

  Future<void> _save() async {
    final displayName = _nameController.text.trim();
    final handle = _handleController.text.trim().replaceAll('@', '');
    final location = _locationController.text.trim();
    final bio = _bioController.text.trim();

    if (displayName.isEmpty || handle.isEmpty) {
      _showProfileErrorDialog('Name and @tag are required.');
      return;
    }
    if (displayName.length > 32) {
      _showProfileErrorDialog('Name must be 32 characters or fewer.');
      return;
    }
    if (handle.length > 20) {
      setState(() => _handleError = 'Use 20 characters or fewer');
      return;
    }

    setState(() {
      _handleError = null;
      _saving = true;
    });
    try {
      String? avatarUrl = widget.profile.avatarUrl;
      String? avatarMediaId;
      final avatarImage = _avatarImage;
      if (avatarImage != null) {
        final thumbnail = await _createProfileThumbnail(avatarImage);
        final uploaded = await ref
            .read(surfRepositoryProvider)
            .uploadPostPhoto(image: avatarImage, thumbnail: thumbnail);
        avatarUrl = uploaded.thumbnailUrl;
        avatarMediaId = uploaded.id;
      }
      String? coverUrl = _removeCover ? null : widget.profile.coverUrl;
      String? coverMediaId;
      final coverImage = _coverImage;
      if (coverImage != null) {
        final cover = await _createProfileCover(
          coverImage,
          width: 1600,
          height: 600,
          quality: 80,
          prefix: 'profile_cover',
        );
        final coverThumbnail = await _createProfileCover(
          coverImage,
          width: 800,
          height: 300,
          quality: 72,
          prefix: 'profile_cover_thumb',
        );
        final uploaded = await ref
            .read(surfRepositoryProvider)
            .uploadPostPhoto(image: cover, thumbnail: coverThumbnail);
        coverUrl = uploaded.url;
        coverMediaId = uploaded.id;
      }
      await ref
          .read(surfRepositoryProvider)
          .updateProfile(
            displayName: displayName,
            handle: handle,
            bio: bio,
            surfSkill: _skill,
            homeRegion: location,
            avatarUrl: avatarUrl,
            avatarMediaId: avatarMediaId,
            coverUrl: coverUrl,
            coverMediaId: coverMediaId,
          );
      ref.invalidate(meProvider);
      ref.invalidate(socialPostsProvider);
      if (!mounted) return;
      Navigator.of(context).pop();
    } catch (error) {
      if (!mounted) return;
      final message = error.toString().replaceFirst('Bad state: ', '');
      if (_isHandleTakenMessage(message)) {
        setState(() => _handleError = 'Tag already taken');
        return;
      }
      _showProfileErrorDialog(message);
    } finally {
      if (mounted) setState(() => _saving = false);
    }
  }

  void _showProfileErrorDialog(String message) {
    final isCommunityRulesError = message.toLowerCase().contains(
      'community rules',
    );
    showDialog<void>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(
          isCommunityRulesError
              ? 'TYDES community guidelines'
              : 'Could not save profile',
        ),
        content: Text(message),
        actions: [
          TextButton(
            onPressed: () => Navigator.of(context).pop(),
            child: const Text('OK'),
          ),
        ],
      ),
    );
  }

  Future<void> _pickAvatar() async {
    final picked = await _imagePicker.pickImage(
      source: ImageSource.gallery,
      maxWidth: 1400,
      imageQuality: 80,
      requestFullMetadata: false,
    );
    if (picked == null || !mounted) return;
    final positioned = await _positionPhoto(picked, cover: false);
    if (positioned == null || !mounted) return;
    final bytes = await positioned.readAsBytes();
    if (!mounted) return;
    setState(() {
      _avatarImage = positioned;
      _avatarBytes = bytes;
    });
  }

  Future<void> _pickCover() async {
    final picked = await _imagePicker.pickImage(
      source: ImageSource.gallery,
      maxWidth: 2400,
      imageQuality: 88,
      requestFullMetadata: false,
    );
    if (picked == null || !mounted) return;
    final positioned = await _positionPhoto(picked, cover: true);
    if (positioned == null || !mounted) return;
    final bytes = await positioned.readAsBytes();
    if (!mounted) return;
    setState(() {
      _coverImage = positioned;
      _coverBytes = bytes;
      _removeCover = false;
    });
  }

  void _clearCover() {
    setState(() {
      _coverImage = null;
      _coverBytes = null;
      _removeCover = true;
    });
  }

  Future<XFile?> _positionPhoto(XFile picked, {required bool cover}) async {
    try {
      final bytes = await picked.readAsBytes();
      await photo_crop.loadLibrary();
      if (!mounted) return null;
      final positioned = await Navigator.of(context).push<Uint8List>(
        MaterialPageRoute(
          builder: (_) =>
              photo_crop.ProfilePhotoCropPage(bytes: bytes, cover: cover),
        ),
      );
      if (positioned == null || !mounted) return null;
      final name =
          'profile_${cover ? 'cover' : 'avatar'}_${DateTime.now().microsecondsSinceEpoch}.jpg';
      if (kIsWeb) {
        return XFile.fromData(positioned, name: name, mimeType: 'image/jpeg');
      }
      final directory = await getTemporaryDirectory();
      final file = await File(
        '${directory.path}/$name',
      ).writeAsBytes(positioned, flush: true);
      return XFile(file.path, mimeType: 'image/jpeg');
    } catch (_) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(
            content: Text(
              'Could not open this photo. Please try another image.',
            ),
          ),
        );
      }
      return null;
    }
  }

  Future<XFile> _createProfileThumbnail(XFile source) async {
    await image_tools.loadLibrary();
    final bytes = await source.readAsBytes();
    final decoded = image_tools.decodeImage(bytes);
    if (decoded == null) return source;

    final resized = image_tools.copyResizeCropSquare(decoded, size: 500);
    final encoded = image_tools.encodeJpg(resized, quality: 72);
    final name = 'profile_thumb_${DateTime.now().microsecondsSinceEpoch}.jpg';
    if (kIsWeb) {
      return XFile.fromData(encoded, name: name, mimeType: 'image/jpeg');
    }
    final tempDir = await getTemporaryDirectory();
    final path = '${tempDir.path}/$name';
    final file = await File(path).writeAsBytes(encoded, flush: true);
    return XFile(
      file.path,
      name: file.uri.pathSegments.last,
      mimeType: 'image/jpeg',
    );
  }

  Future<XFile> _createProfileCover(
    XFile source, {
    required int width,
    required int height,
    required int quality,
    required String prefix,
  }) async {
    await image_tools.loadLibrary();
    final bytes = await source.readAsBytes();
    final decoded = image_tools.decodeImage(bytes);
    if (decoded == null) return source;

    final targetRatio = width / height;
    final sourceRatio = decoded.width / decoded.height;
    final cropWidth = sourceRatio > targetRatio
        ? (decoded.height * targetRatio).round()
        : decoded.width;
    final cropHeight = sourceRatio > targetRatio
        ? decoded.height
        : (decoded.width / targetRatio).round();
    final cropped = image_tools.copyCrop(
      decoded,
      x: ((decoded.width - cropWidth) / 2).round(),
      y: ((decoded.height - cropHeight) / 2).round(),
      width: cropWidth,
      height: cropHeight,
    );
    final resized = image_tools.copyResize(
      cropped,
      width: width,
      height: height,
    );
    final encoded = image_tools.encodeJpg(resized, quality: quality);
    final name = '${prefix}_${DateTime.now().microsecondsSinceEpoch}.jpg';
    if (kIsWeb) {
      return XFile.fromData(encoded, name: name, mimeType: 'image/jpeg');
    }
    final tempDir = await getTemporaryDirectory();
    final path = '${tempDir.path}/$name';
    final file = await File(path).writeAsBytes(encoded, flush: true);
    return XFile(
      file.path,
      name: file.uri.pathSegments.last,
      mimeType: 'image/jpeg',
    );
  }

  @override
  Widget build(BuildContext context) {
    final bottomInset = MediaQuery.of(context).viewInsets.bottom;
    final theme = Theme.of(context);
    final isDark = theme.brightness == Brightness.dark;
    return SafeArea(
      child: Padding(
        padding: EdgeInsets.fromLTRB(20, 12, 20, 24 + bottomInset),
        child: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const SizedBox(height: 16),
              Center(
                child: Column(
                  children: [
                    TydesProfileAvatar(
                      size: 84,
                      displayName: widget.profile.displayName,
                      backgroundColor: isDark
                          ? theme.colorScheme.primaryContainer
                          : const Color(0xFFE6F3F1),
                      foregroundColor: isDark
                          ? theme.colorScheme.onPrimaryContainer
                          : tydesAvatarForeground,
                      imageUrl: widget.profile.avatarUrl,
                      image: _avatarBytes == null
                          ? null
                          : MemoryImage(_avatarBytes!),
                    ),
                    const SizedBox(height: 10),
                    TextButton.icon(
                      onPressed: _saving ? null : _pickAvatar,
                      icon: const Icon(Icons.photo_camera_outlined),
                      label: const Text('Change profile picture'),
                    ),
                  ],
                ),
              ),
              const SizedBox(height: 16),
              AspectRatio(
                aspectRatio: 8 / 3,
                child: ClipRRect(
                  borderRadius: BorderRadius.circular(18),
                  child: Stack(
                    fit: StackFit.expand,
                    children: [
                      const DecoratedBox(
                        decoration: BoxDecoration(
                          gradient: LinearGradient(
                            colors: [
                              Color(0xFF064D63),
                              Color(0xFF0AAFB3),
                              Color(0xFFE9B872),
                            ],
                            begin: Alignment.topLeft,
                            end: Alignment.bottomRight,
                          ),
                        ),
                      ),
                      if (_coverBytes != null)
                        Image.memory(_coverBytes!, fit: BoxFit.cover)
                      else if (!_removeCover &&
                          widget.profile.coverUrl != null &&
                          widget.profile.coverUrl!.isNotEmpty)
                        Image.network(
                          widget.profile.coverUrl!,
                          fit: BoxFit.cover,
                          webHtmlElementStrategy:
                              WebHtmlElementStrategy.fallback,
                          errorBuilder: (_, _, _) => const SizedBox.shrink(),
                        ),
                      const DecoratedBox(
                        decoration: BoxDecoration(
                          gradient: LinearGradient(
                            colors: [Color(0x5C003B48), Color(0x26001319)],
                            begin: Alignment.centerLeft,
                            end: Alignment.centerRight,
                          ),
                        ),
                      ),
                      if (_coverBytes == null &&
                          (_removeCover ||
                              (widget.profile.coverUrl == null ||
                                  widget.profile.coverUrl!.isEmpty)))
                        const Center(
                          child: Icon(
                            Icons.landscape_outlined,
                            color: Colors.white70,
                            size: 36,
                          ),
                        ),
                    ],
                  ),
                ),
              ),
              Row(
                mainAxisAlignment: MainAxisAlignment.center,
                children: [
                  TextButton.icon(
                    onPressed: _saving ? null : _pickCover,
                    icon: const Icon(Icons.add_photo_alternate_outlined),
                    label: const Text('Change cover photo'),
                  ),
                  if (_coverBytes != null ||
                      (!_removeCover && widget.profile.coverUrl != null))
                    TextButton(
                      onPressed: _saving ? null : _clearCover,
                      child: const Text('Remove'),
                    ),
                ],
              ),
              Center(
                child: Text(
                  'Best size: 1600 × 600. TYDES crops it to fit every screen.',
                  textAlign: TextAlign.center,
                  style: TextStyle(
                    fontSize: 12,
                    color: isDark
                        ? theme.colorScheme.onSurfaceVariant
                        : const Color(0xFF65757A),
                  ),
                ),
              ),
              const SizedBox(height: 10),
              TextField(
                controller: _nameController,
                textCapitalization: TextCapitalization.words,
                maxLength: 32,
                decoration: const InputDecoration(
                  labelText: 'Name',
                  hintText: 'Your display name',
                ),
              ),
              const SizedBox(height: 14),
              TextField(
                controller: _handleController,
                maxLength: 20,
                decoration: InputDecoration(
                  labelText: '@tag',
                  hintText: 'yourtag',
                  prefixText: '@',
                  errorText: _handleError,
                ),
              ),
              const SizedBox(height: 14),
              TextField(
                controller: _locationController,
                textCapitalization: TextCapitalization.words,
                maxLength: 40,
                decoration: const InputDecoration(
                  labelText: 'Location (optional)',
                  hintText: 'Bali, Gold Coast, Canggu...',
                ),
              ),
              const SizedBox(height: 14),
              Text('Surf level', style: Theme.of(context).textTheme.titleSmall),
              const SizedBox(height: 8),
              SegmentedButton<String>(
                segments: const [
                  ButtonSegment<String>(
                    value: 'beginner',
                    label: Text('Beginner'),
                  ),
                  ButtonSegment<String>(
                    value: 'intermediate',
                    label: Text('Skilled'),
                  ),
                  ButtonSegment<String>(value: 'pro', label: Text('Pro')),
                ],
                selected: {_skill},
                onSelectionChanged: _saving
                    ? null
                    : (selection) => setState(() => _skill = selection.first),
              ),
              const SizedBox(height: 14),
              TextField(
                controller: _bioController,
                maxLines: 4,
                maxLength: 180,
                decoration: const InputDecoration(
                  labelText: 'Bio',
                  hintText:
                      'Tell people what kind of waves and surf trips you are into.',
                ),
              ),
              const SizedBox(height: 18),
              SizedBox(
                width: double.infinity,
                child: FilledButton(
                  onPressed: _saving ? null : _save,
                  child: Text(_saving ? 'Saving...' : 'Save profile'),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

bool _isHandleTakenMessage(String message) {
  return message.toLowerCase().contains('tag is already taken') ||
      message.toLowerCase().contains('tag already taken');
}
