# Choose which Windows applications to share

On the computer sharing its screen, open **Settings → General → Audio Input
Device**, select **System Sound**, then open **Application audio**. Choose a mode
and click **Apply**.

| Mode | What the remote viewer hears |
| --- | --- |
| All system sound | The ordinary RustDesk system audio. |
| Exclude selected applications | Audio from the other eligible applications. |
| Only selected applications | Audio from the selected, running applications. An empty list shares silence. |

Search the list for running programs or use **Choose .exe files** to select
an application that is closed. **Cancel** keeps the current mix.

For example, in **Exclude selected applications**, select `oopz.exe` and
leave your game unselected. In the usual
setup where the game and Oopz run independently, you hear both in your headset.
Your friend hears the game through RustDesk and your conversation through Oopz.
Only the sharing computer needs the modified client. The filter requires Windows
build 20348 or later.

## What the selection covers

- Settings use executable names, so selections survive a restart and apply to
  all programs with that filename. A browser and its tabs may share one audio
  process.
- The filter discovers desktop applications playing to the default Windows
  output. Windows process loopback captures the playback of each admitted
  process tree across its audio devices. A separate app that mixes or monitors
  other apps can therefore replay their sound under its own name.
- Windows captures a process together with its children. When a game launches
  an excluded child, the filter can also silence the game's own stream while
  that child is running. Some system sounds are omitted, and short sounds from
  a newly detected app may start late. If a voice application uses a separate
  playback helper, select its executable too. A helper that starts and exits
  between process checks can escape classification.

## Test the mix

With a second client, listen to the game and voice chat together. Apply the
exclusions, restart the voice app, then start another permitted player. Check
that the shared game and new player remain audible and the selected apps
remain absent. Switch to **Only selected applications** and select just the
game. The other player should disappear from the remote audio. Clear this list
to share silence. Switch to **All system sound** to restore the original mix.

For a repeatable capture test with four distinguishable tone players, run
`python res/windows_audio_test/test_filtered_audio.py` from an x64 Visual Studio
Developer Command Prompt on a Windows machine with an active playback device.
