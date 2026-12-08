import 'dart:convert';

import 'package:file_picker/file_picker.dart';
import 'package:flutter/material.dart';
import 'package:flutter_hbb/common.dart';
import 'package:flutter_hbb/models/application_audio_policy.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:flutter_hbb/utils/platform_channel.dart';

const _option = 'audio-excluded-apps';
const _choicesOption = 'application-audio-picker-selections';
const _title = 'Application audio';
const _modeLabels = {
  ApplicationAudioMode.all: 'All system sound',
  ApplicationAudioMode.exclude: 'Exclude selected applications',
  ApplicationAudioMode.include: 'Only selected applications',
};
typedef _EditResult = ({ApplicationAudioPolicy policy, String choices});

class AudioApplications extends StatefulWidget {
  const AudioApplications({super.key});

  @override
  State<AudioApplications> createState() => _AudioApplicationsState();
}

class _AudioApplicationsState extends State<AudioApplications> {
  @override
  Widget build(BuildContext context) {
    final raw = bind.mainGetOptionSync(key: _option);
    final policy = ApplicationAudioPolicy.decode(raw);
    if (policy == null) return Text(translate('audio-policy-unsupported'));
    final fixed = isOptionFixed(_option);
    if (windowsBuildNumber < 20348) {
      return Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(translate('audio-exclusion-windows-version')),
          if (policy.mode != ApplicationAudioMode.all && !fixed)
            TextButton(
              onPressed: () async {
                await bind.mainSetOption(key: _option, value: '');
                if (mounted) setState(() {});
              },
              child: Text(translate('Share all system sound')),
            ),
        ],
      );
    }
    final count = policy.mode == ApplicationAudioMode.all
        ? ''
        : ' (${policy.apps.length})';
    return Align(
      alignment: AlignmentDirectional.centerStart,
      child: TextButton.icon(
        icon: const Icon(Icons.tune),
        label: Text(
            '${translate(_title)} · ${translate(_modeLabels[policy.mode]!)}$count'),
        onPressed: fixed ? null : () => edit(raw, policy),
      ),
    );
  }

  Future<void> edit(String raw, ApplicationAudioPolicy policy) async {
    final choices = bind.mainGetLocalOption(key: _choicesOption);
    final result = await showDialog<_EditResult>(
      context: context,
      builder: (_) => _ApplicationPicker(policy: policy, choices: choices),
    );
    if (!mounted || result == null) return;
    if (bind.mainGetOptionSync(key: _option) != raw) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text(translate('audio-policy-changed'))),
      );
      setState(() {});
      return;
    }
    final value = result.policy.encode();
    if (value != raw) await bind.mainSetOption(key: _option, value: value);
    if (choices != result.choices) {
      await bind.mainSetLocalOption(key: _choicesOption, value: result.choices);
    }
    if (mounted) setState(() {});
  }
}

class _ApplicationPicker extends StatefulWidget {
  final ApplicationAudioPolicy policy;
  final String choices;
  const _ApplicationPicker({required this.policy, required this.choices});

  @override
  State<_ApplicationPicker> createState() => _ApplicationPickerState();
}

class _ApplicationPickerState extends State<_ApplicationPicker> {
  late var mode = widget.policy.mode;
  final names = <String, String>{};
  final choices = {
    ApplicationAudioMode.include: <String>{},
    ApplicationAudioMode.exclude: <String>{},
  };
  final previouslySelected = <String>{};
  String query = '';
  bool loading = true;
  bool listingFailed = false;

  @override
  void initState() {
    super.initState();
    Object? cached;
    if (widget.choices.isNotEmpty) {
      try {
        cached = jsonDecode(widget.choices);
      } on FormatException {
        // Cached picker choices are independent of the authoritative host policy.
      }
    }
    for (final entry in choices.entries) {
      final stored = cached is Map ? cached[entry.key.name] : null;
      final values = entry.key == mode ? widget.policy.apps : stored;
      if (values is! List) continue;
      for (final name in values.whereType<String>()) {
        if (!ApplicationAudioPolicy.isExecutableName(name)) continue;
        final key = name.toLowerCase();
        names[key] = name;
        entry.value.add(key);
        previouslySelected.add(key);
      }
    }
    loadApplications();
  }

  Future<void> loadApplications() async {
    try {
      final running =
          await RdPlatformChannel.instance.getRunningAudioCandidates();
      if (!mounted) return;
      for (final name in running) {
        if (ApplicationAudioPolicy.isExecutableName(name)) {
          names.putIfAbsent(name.toLowerCase(), () => name);
        }
      }
    } catch (e) {
      if (!mounted) return;
      listingFailed = true;
      debugPrint('Could not list audio applications: $e');
    }
    if (mounted) setState(() => loading = false);
  }

  Future<void> browse() async {
    final editing = mode;
    final files = await FilePicker.platform.pickFiles(
      type: FileType.custom,
      allowedExtensions: ['exe'],
      allowMultiple: true,
    );
    if (!mounted || files == null) return;
    setState(() {
      for (final file in files.files) {
        final name = file.name;
        if (!ApplicationAudioPolicy.isExecutableName(name)) continue;
        final key = name.toLowerCase();
        names[key] = name;
        choices[editing]!.add(key);
      }
    });
  }

  void apply() {
    final remembered = {
      for (final entry in choices.entries)
        entry.key.name:
            (entry.value.toList()..sort()).map((key) => names[key]!).toList(),
    };
    Navigator.pop(context, (
      policy: ApplicationAudioPolicy(mode, remembered[mode.name] ?? []),
      choices: jsonEncode(remembered),
    ));
  }

  @override
  Widget build(BuildContext context) {
    final filtersApps = mode != ApplicationAudioMode.all;
    final selected = choices[mode];
    final visible = names.keys.where((key) => key.contains(query)).toList()
      ..sort((a, b) {
        final aSaved = previouslySelected.contains(a);
        final bSaved = previouslySelected.contains(b);
        if (aSaved != bSaved) return aSaved ? -1 : 1;
        return a.compareTo(b);
      });
    return AlertDialog(
      title: Text(translate(_title)),
      content: SizedBox(
        width: 420,
        height: filtersApps ? 390 : null,
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            DropdownButton<ApplicationAudioMode>(
              value: mode,
              isExpanded: true,
              items: [
                for (final value in ApplicationAudioMode.values)
                  DropdownMenuItem(
                      value: value,
                      child: Text(translate(_modeLabels[value]!))),
              ],
              onChanged: (value) {
                if (value != null)
                  setState(() {
                    mode = value;
                    query = '';
                  });
              },
            ),
            if (filtersApps) ...[
              Text(translate('audio-applications-scope-tip')),
              if (mode == ApplicationAudioMode.include && selected!.isEmpty)
                Text(translate('audio-include-empty-tip')),
              TextField(
                key: ValueKey(mode),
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
                            child: Text(translate('No matching applications')))
                        : ListView.builder(
                            itemCount: visible.length,
                            itemBuilder: (context, index) {
                              final key = visible[index];
                              return CheckboxListTile(
                                title: Text(names[key]!),
                                value: selected!.contains(key),
                                controlAffinity:
                                    ListTileControlAffinity.leading,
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
            ]
          ],
        ),
      ),
      actions: [
        TextButton(
          onPressed: () => Navigator.pop(context),
          child: Text(translate('Cancel')),
        ),
        TextButton(onPressed: apply, child: Text(translate('Apply'))),
      ],
    );
  }
}
