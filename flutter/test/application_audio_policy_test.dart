import 'package:flutter_hbb/models/application_audio_policy.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  test('Linux identities distinguish case and reject paths', () {
    final policy =
        ApplicationAudioPolicy.decode('["game","Game","game"]', linux: true)!;
    expect(policy.apps, ['game', 'Game']);
    expect(
      ApplicationAudioPolicy.decode('["/usr/bin/game"]', linux: true),
      isNull,
    );
    expect(ApplicationAudioPolicy.decode('["game?.exe"]'), isNull);
  });
  test('the legacy exclusion list retains its meaning and spelling', () {
    final policy =
        ApplicationAudioPolicy.decode('["Oopz.exe","OOPZ.EXE","Game.exe"]')!;
    expect(policy.mode, ApplicationAudioMode.exclude);
    expect(policy.encode(), '["Oopz.exe","Game.exe"]');
    expect(ApplicationAudioPolicy.decode('[]')!.mode, ApplicationAudioMode.all);
  });

  test('empty inclusion survives saving and reopening as silence', () {
    const include = ApplicationAudioPolicy(ApplicationAudioMode.include, []);
    final reopened = ApplicationAudioPolicy.decode(include.encode())!;
    expect(reopened.mode, ApplicationAudioMode.include);
    expect(reopened.apps, isEmpty);
    expect(ApplicationAudioPolicy.decode('')!.mode, ApplicationAudioMode.all);
  });

  test(
    'unrecognized or malformed restrictions are not editable as share all',
    () {
      for (final raw in [
        '{"v":3,"mode":"include","apps":["game.exe"]}',
        '{"v":2,"mode":"include","apps":[],"future":true}',
        '{"v":2,"mode":"include","apps":"game.exe"}',
        '["game.exe","invalid"]',
        r'["C:\\path\\game.exe"]',
      ]) {
        expect(ApplicationAudioPolicy.decode(raw), isNull);
      }
    },
  );
}
