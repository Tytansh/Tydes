const uploadVideoMaxSeconds = 60.5;

/// A picker MIME label is advisory; the server still validates actual bytes.
/// Prefer known container extensions over generic or inconsistent OS labels.
String videoContentType(String name, String? provided) {
  final extension = name.trim().toLowerCase().split('.').last;
  const types = {
    'mp4': 'video/mp4',
    'mov': 'video/quicktime',
    'm4v': 'video/x-m4v',
    'webm': 'video/webm',
    'avi': 'video/x-msvideo',
    'mkv': 'video/x-matroska',
    '3gp': 'video/3gpp',
  };
  if (types.containsKey(extension)) return types[extension]!;
  final type = provided?.split(';').first.trim().toLowerCase();
  if (type == 'video/mov') return 'video/quicktime';
  if (type == 'video/m4v') return 'video/x-m4v';
  if (type != null && type.startsWith('video/')) return type;
  return 'application/octet-stream';
}

bool supportedVideoContainer(String name, String? provided) => const {
  'video/mp4',
  'video/quicktime',
  'video/x-m4v',
}.contains(videoContentType(name, provided));
