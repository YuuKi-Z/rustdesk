import 'dart:convert';

import 'package:file_picker/file_picker.dart';
import 'package:flutter/material.dart';
import 'package:flutter_hbb/common.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:flutter_hbb/utils/platform_channel.dart';

const _option = 'audio-excluded-apps';
const _title = 'Exclude applications from system sound';

String? _executableName(String path) {
  final name = path.split(RegExp(r'[/\\]')).last;
  return name.toLowerCase().endsWith('.exe') && name.length > 4 ? name : null;
}

Map<String, String> _savedNames(String value) {
  if (value.isNotEmpty) {
    try {
      final entries = jsonDecode(value);
      if (entries is List) {
        return {
          for (final path in entries.whereType<String>())
            if (_executableName(path) case final String name)
              name.toLowerCase(): name,
        };
      }
    } on FormatException {
      // An invalid setting can be cleared or replaced in the editor.
    }
  }
  return {};
}

class AudioExclusions extends StatefulWidget {
  const AudioExclusions({super.key});

  @override
  State<AudioExclusions> createState() => _AudioExclusionsState();
}

class _AudioExclusionsState extends State<AudioExclusions> {
  @override
  Widget build(BuildContext context) {
    final raw = bind.mainGetOptionSync(key: _option);
    final names = _savedNames(raw);
    final supported = windowsBuildNumber >= 20348;
    final fixed = isOptionFixed(_option);
    if (!supported) {
      return Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(translate('audio-exclusion-windows-version')),
          if (raw.isNotEmpty && !fixed)
            TextButton(
              onPressed: () => save(''),
              child: Text(translate('Clear audio exclusions')),
            ),
        ],
      );
    }
    return Align(
      alignment: AlignmentDirectional.centerStart,
      child: TextButton.icon(
        icon: const Icon(Icons.volume_off_outlined),
        label: Text('${translate(_title)} (${names.length})'),
        onPressed: fixed
            ? null
            : () async {
                final result = await showDialog<List<String>>(
                  context: context,
                  builder: (_) => _ApplicationPicker(saved: names),
                );
                if (result == null) return;
                final value = result.isEmpty ? '' : jsonEncode(result);
                if (value != raw) await save(value);
              },
      ),
    );
  }

  Future<void> save(String value) async {
    await bind.mainSetOption(key: _option, value: value);
    if (mounted) setState(() {});
  }
}

class _ApplicationPicker extends StatefulWidget {
  final Map<String, String> saved;
  const _ApplicationPicker({required this.saved});

  @override
  State<_ApplicationPicker> createState() => _ApplicationPickerState();
}

class _ApplicationPickerState extends State<_ApplicationPicker> {
  late final names = Map<String, String>.of(widget.saved);
  late final selected = widget.saved.keys.toSet();
  String query = '';
  bool loading = true;
  bool listingFailed = false;

  @override
  void initState() {
    super.initState();
    loadApplications();
  }

  Future<void> loadApplications() async {
    try {
      final running =
          await RdPlatformChannel.instance.getRunningAudioCandidates();
      if (!mounted) return;
      for (final path in running) {
        final name = _executableName(path);
        if (name != null) names.putIfAbsent(name.toLowerCase(), () => name);
      }
    } catch (e) {
      if (!mounted) return;
      listingFailed = true;
      debugPrint('Could not list audio applications: $e');
    }
    if (mounted) setState(() => loading = false);
  }

  Future<void> browse() async {
    final files = await FilePicker.platform.pickFiles(
      type: FileType.custom,
      allowedExtensions: ['exe'],
      allowMultiple: true,
    );
    if (!mounted || files == null) return;
    setState(() {
      for (final file in files.files) {
        final name = _executableName(file.name);
        if (name == null) continue;
        final key = name.toLowerCase();
        names[key] = name;
        selected.add(key);
      }
    });
  }

  @override
  Widget build(BuildContext context) {
    final visible = names.keys.where((key) => key.contains(query)).toList()
      ..sort((a, b) {
        // Keep saved applications first without moving rows as they are toggled.
        final aSaved = widget.saved.containsKey(a);
        final bSaved = widget.saved.containsKey(b);
        if (aSaved != bSaved) return aSaved ? -1 : 1;
        return a.compareTo(b);
      });
    return AlertDialog(
      title: Text(translate(_title)),
      content: SizedBox(
        width: 420,
        height: 360,
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(translate('audio-exclusion-tip')),
            TextField(
              decoration: InputDecoration(
                prefixIcon: const Icon(Icons.search),
                hintText: translate('Search'),
              ),
              onChanged: (value) =>
                  setState(() => query = value.trim().toLowerCase()),
            ),
            if (listingFailed) Text(translate('audio-exclusion-list-error')),
            Expanded(
              child: loading
                  ? const Center(child: CircularProgressIndicator())
                  : visible.isEmpty
                      ? Center(
                          child: Text(translate('No matching applications')),
                        )
                      : ListView.builder(
                          itemCount: visible.length,
                          itemBuilder: (context, index) {
                            final key = visible[index];
                            return CheckboxListTile(
                              title: Text(names[key]!),
                              value: selected.contains(key),
                              controlAffinity: ListTileControlAffinity.leading,
                              onChanged: (checked) => setState(() {
                                if (checked == true) {
                                  selected.add(key);
                                } else {
                                  selected.remove(key);
                                }
                              }),
                            );
                          },
                        ),
            ),
            TextButton.icon(
              onPressed: browse,
              icon: const Icon(Icons.folder_open),
              label: Text(translate('Choose .exe files')),
            ),
          ],
        ),
      ),
      actions: [
        TextButton(
          onPressed: () => Navigator.pop(context),
          child: Text(translate('Cancel')),
        ),
        TextButton(
          onPressed: () {
            final keys = selected.toList()..sort();
            Navigator.pop(context, keys.map((key) => names[key]!).toList());
          },
          child: Text(translate('Apply')),
        ),
      ],
    );
  }
}
