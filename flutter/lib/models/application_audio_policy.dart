import 'dart:convert';

enum ApplicationAudioMode { all, exclude, include }

class ApplicationAudioPolicy {
  final ApplicationAudioMode mode;
  final List<String> apps;

  const ApplicationAudioPolicy(this.mode, this.apps);

  static bool isExecutableName(String name, {bool linux = false}) {
    if (name.isEmpty || RegExp(r'[/\x00-\x1f\x7f-\x9f]').hasMatch(name)) {
      return false;
    }
    if (linux) return utf8.encode(name).length <= 255;
    return name.length > 4 &&
        name.length <= 255 &&
        name.toLowerCase().endsWith('.exe') &&
        !RegExp(r'[\\:<>"|?*]').hasMatch(name);
  }

  static String identity(String name, {bool linux = false}) =>
      linux ? name : name.toLowerCase();

  // null keeps unknown versions or malformed policies read-only in the UI.
  static ApplicationAudioPolicy? decode(String raw, {bool linux = false}) {
    const all = ApplicationAudioPolicy(ApplicationAudioMode.all, []);
    if (raw.isEmpty) return all;
    try {
      final value = jsonDecode(raw);
      List entries;
      ApplicationAudioMode mode;
      if (value is List) {
        if (value.isEmpty) return all;
        entries = value;
        mode = ApplicationAudioMode.exclude;
      } else if (value is Map &&
          value.length == 3 &&
          value['v'] is int &&
          value['v'] == 2 &&
          value['mode'] == 'include' &&
          value['apps'] is List) {
        entries = value['apps'];
        mode = ApplicationAudioMode.include;
      } else {
        return null;
      }
      final names = <String, String>{};
      for (final name in entries) {
        if (name is! String || !isExecutableName(name, linux: linux)) {
          return null;
        }
        names.putIfAbsent(identity(name, linux: linux), () => name);
      }
      return ApplicationAudioPolicy(mode, names.values.toList());
    } on FormatException {
      return null;
    }
  }

  String encode() {
    switch (mode) {
      case ApplicationAudioMode.all:
        return '';
      case ApplicationAudioMode.exclude:
        return apps.isEmpty ? '' : jsonEncode(apps);
      case ApplicationAudioMode.include:
        return jsonEncode({'v': 2, 'mode': 'include', 'apps': apps});
    }
  }
}
