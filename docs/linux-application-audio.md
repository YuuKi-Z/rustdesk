# Choose which Linux applications to share

On the computer sharing its screen, open **Settings → General → Audio Input
Device**. Choose **System Sound** to follow the default output, or choose the
monitor of a specific output. Open **Application audio**.

| Mode | What the viewer hears |
| --- | --- |
| All system sound | RustDesk's usual capture of the selected output. |
| Exclude selected applications | Identifiable applications playing on that output, except those you selected. |
| Only selected applications | The selected applications playing on that output. An empty list shares silence. |

To share a game while chatting, start the game and let it play sound. Choose
**Only selected applications**, check the game's executable, and click **Apply**.
You can also choose **Exclude selected applications** and check your chat
client. Your headset continues playing the original mix. The viewer can use the
official RustDesk client.

The picker lists playback streams visible to PulseAudio or the PulseAudio
compatibility service of PipeWire. If an application is closed, select its
executable file or open the picker again after it starts playing. Selections
use the binary name reported by the sound server and are case-sensitive. For
example, the native PipeWire player `pw-play` appears as `pw-cat`. A
browser can share an audio process across tabs. Applications launched by
scripts may play through a helper with a different executable name.

On software outputs, shared audio follows each application's playback volume,
the output volume and the monitor volume, including mute and stereo balance.
Physical volume controls applied after the monitor can change speaker loudness
independently of the shared audio.

During filtering, playback streams without a binary name are skipped. Apps
that use a device directly and do not appear on the sound server cannot be
selected. Choosing a microphone captures that microphone. To return to the
ordinary desktop mix, choose **System Sound → Application audio → All system
sound**.
