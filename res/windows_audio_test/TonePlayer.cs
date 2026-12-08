using System;
using System.Media;

internal static class TonePlayer
{
    public static int Main(string[] args)
    {
        if (args.Length != 1) return 2;
        using (var tone = new SoundPlayer(args[0]))
        {
            tone.Load();
            tone.PlayLooping();
            Console.WriteLine("ready");
            Console.Out.Flush();
            Console.ReadLine();
            tone.Stop();
        }
        return 0;
    }
}
