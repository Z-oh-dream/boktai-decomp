// SPDX-License-Identifier: MPL-2.0
using Boksol;
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Security.Cryptography;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

internal static class DsPipeCheck
{
    private const int Screen = 256 * 192;
    private const string Top = "8123c216413f82bbaa0339c27a43d9822c2a043e20662b27c97874429b996e9a";
    private const string Bottom = "355d3ed2f1beb86f12039a56fa1e59edd055b1e220946a50a67eb05fbcd590da";
    private const string WirelessMethod = "b9b6ebbdb3d693dbf9404a79339de35702b06fdff04758665420f3b0a883a439";
    private const string WirelessSave = "f1556810d9c41165c119c0798b54fd8bb9cdf82e60da769e65019c625cbd1f8e";

    private static async Task<int> Main(string[] args)
    {
        if (args.Length != 3)
        {
            Console.Error.WriteLine("Usage: DsPipeCheck <private-client-root> <staged-nds> <input-json>");
            return 2;
        }
        try
        {
            var game = Array.Find(Game.All, title => title.IsDs);
            string root = Path.GetFullPath(args[0]), path = Path.GetFullPath(args[1]);
            if (game.ReadHash(path) != game.KnownHash || new FileInfo(Path.ChangeExtension(path, ".sav")).Length != 65536)
                throw new IOException("Expected a private ALKJ 1.0 ROM and 64 KiB battle-save copy.");
            var rom = new PreparedRom(path, game.KnownHash);
            string executable = DsRecompCore.InstalledRunner(game, rom, root);
            if (executable == null) throw new IOException("Install the test runner under the supplied client root.");
            await TestWire(executable, rom, args[2]);
            await TestClient(game, rom, root);
            Console.WriteLine("DS runner pipes, original input/presentation and client session passed.");
            return 0;
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine(ex);
            return 1;
        }
    }

    private static async Task TestWire(string executable, PreparedRom rom, string script)
    {
        var events = new JavaScriptSerializer().Deserialize<Dictionary<string, int>[]>(File.ReadAllText(script));
        var keysAtFrame = new Dictionary<int, int>();
        foreach (var item in events) keysAtFrame.Add(item["frame"], item["keys"]);
        using var native = await DsRecompCore.Open(executable, rom, CancellationToken.None);
        var clock = Stopwatch.StartNew();
        var pixels = new int[2 * Screen];
        var pcm = new short[4096];
        int keys = 0, audioLength = 0;
        bool audioHasSignal = false;
        for (int frame = 1; frame <= 1280; ++frame)
        {
            if (keysAtFrame.TryGetValue(frame, out int update)) keys = update;
            int count = native.Step(keys, -1, pixels, pcm);
            audioLength += count;
            for (int index = 0; index < count && !audioHasSignal; ++index) audioHasSignal = pcm[index] != 0;
        }
        string top = HashScreen(pixels, 0), bottom = HashScreen(pixels, Screen);
        Console.WriteLine($"Boot in {clock.Elapsed.TotalSeconds:F1}s; top {top}; bottom {bottom}.");
        if (top != Top || bottom != Bottom)
        {
            SaveFrame(pixels, Path.Combine(Path.GetDirectoryName(rom.Path), "unexpected-wireless-entry.png"));
            throw new IOException("Key input did not reach the same original wireless entry on both screens.");
        }
        if (!audioHasSignal || audioLength < native.SampleRate || native.SampleRate != 33513982 / 1024)
            throw new IOException("Expected the original interleaved stereo PCM stream.");
        Advance(native, 1, -1, 4, pixels, pcm);
        Advance(native, 0, -1, 100, pixels, pcm);
        if (HashScreen(pixels, Screen) != WirelessMethod)
            throw new IOException("A did not advance to the original wireless method menu.");
        SaveFrame(pixels, Path.Combine(Path.GetDirectoryName(rom.Path), "method.png"));
        Advance(native, 0, 100 | (49 << 8), 6, pixels, pcm);
        Advance(native, 0, -1, 100, pixels, pcm);
        if (HashScreen(pixels, Screen) != WirelessSave)
            throw new IOException("Touching the DS wireless row did not advance to the original save selection.");
        SaveFrame(pixels, Path.Combine(Path.GetDirectoryName(rom.Path), "after-touch.png"));
        native.Finish();
        Console.WriteLine($"{audioLength / 2} stereo frames at {native.SampleRate} Hz with nonzero samples.");
    }

    private static async Task TestClient(Game game, PreparedRom rom, string root)
    {
        using var session = await CoreSession.Open(game, rom, root, null, CancellationToken.None);
        try
        {
            if (!session.UsesNativeDs || !session.IsDs || session.Width != 256 || session.Height != 384)
                throw new IOException("The Windows client did not select the installed native DS runner.");
            var elapsed = Stopwatch.StartNew();
            while (elapsed.Elapsed < TimeSpan.FromSeconds(10))
            {
                if (session.Completion.IsCompleted) await session.Completion;
                using var frame = session.CaptureDisplay();
                if (frame != null && frame.Width == 256 && frame.Height == 384) return;
                await Task.Delay(35);
            }
            throw new IOException("The native DS client did not present a dual-screen frame.");
        }
        finally { await session.Stop(); }
    }

    private static void Advance(DsRecompCore native, int keys, int touch, int frames, int[] pixels, short[] pcm)
    {
        for (int frame = 0; frame < frames; ++frame) native.Step(keys, touch, pixels, pcm);
    }

    private static string HashScreen(int[] pixels, int offset)
    {
        var rgb = new byte[3 * Screen];
        for (int i = 0; i < Screen; ++i)
        {
            int pixel = pixels[offset + i];
            rgb[3 * i] = (byte)(pixel >> 16);
            rgb[3 * i + 1] = (byte)(pixel >> 8);
            rgb[3 * i + 2] = (byte)pixel;
        }
        using var sha = SHA256.Create();
        return BitConverter.ToString(sha.ComputeHash(rgb)).Replace("-", "").ToLowerInvariant();
    }

    private static void SaveFrame(int[] pixels, string path)
    {
        using var bitmap = new Bitmap(256, 384, System.Drawing.Imaging.PixelFormat.Format32bppArgb);
        var bounds = new Rectangle(0, 0, 256, 384);
        var data = bitmap.LockBits(bounds, System.Drawing.Imaging.ImageLockMode.WriteOnly, bitmap.PixelFormat);
        try { System.Runtime.InteropServices.Marshal.Copy(pixels, 0, data.Scan0, pixels.Length); }
        finally { bitmap.UnlockBits(data); }
        bitmap.Save(path, System.Drawing.Imaging.ImageFormat.Png);
    }
}
