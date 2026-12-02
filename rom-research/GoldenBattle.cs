// SPDX-License-Identifier: MPL-2.0
using System;
using System.IO;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using Boksol;

internal static class GoldenBattle
{
    public static async Task<int> Main(string[] args)
    {
        Console.OutputEncoding = System.Text.Encoding.UTF8;
        try
        {
            int seat = Int32.Parse(args[3]);
            int count = Int32.Parse(args[4]);
            var game = Game.IdentifyRom(args[0]);
            game.RomPath = args[0];
            game.OriginalHash = game.ReadHash(game.RomPath);
            var image = game.ReadImage();
            var save = BattleSaves.ReadPreset(game, image.Hash) ?? throw new IOException("Battle preset is missing");
            Directory.CreateDirectory(args[1]);
            if (game.Id == "boktai2")
            {
                var profile = new byte[72];
                System.Text.Encoding.ASCII.GetBytes("B2L1").CopyTo(profile, 0);
                profile[4] = (byte)((seat - 1) % 3);
                profile[8] = 59;
                File.WriteAllBytes(Path.Combine(args[1], "boktai2-loadout.dat"), profile);
            }
            using var search = new CodeRoom();
            using var start = new SemaphoreSlim(0, 1);
            using var lifetime = new CancellationTokenSource(TimeSpan.FromSeconds(165));
            int started = 0;
            var observer = new Progress<RoomRoster>(roster =>
            {
                Console.WriteLine("Roster " + roster.LocalSeat + " " + roster.Joined);
                if (roster.CanStart && roster.Joined == count && Interlocked.Exchange(ref started, 1) == 0)
                    start.Release();
            });
            using var match = await search.Find(args[5], game.Id, image.Hash, new Uri(args[2]),
                "Trace-" + seat, count, observer, start);
            if (match.Seat != seat || match.Count != count) throw new IOException("Unexpected room seat or count");
            var rom = await BattleLaunch.Prepare(game, args[1], image, save, args[6], match, lifetime.Token,
                preserveRomBytes: true);
            if (!rom.HasBattleStart || (game.IsDs && !rom.DirectDs))
                throw new IOException("The room did not select a compatible entry checkpoint");
            SaveInitialFiles(game, rom);
            using var session = await CoreSession.Open(game, rom, args[6], match, lifetime.Token);
            try
            {
                string entered = await BattleLaunch.Enter(game, rom, session, match, lifetime.Token);
                if (game.Id == "boktai3")
                {
                    if (session.BattleStatus != 2) throw new IOException(entered);
                    for (int step = 0; step < 6; step++)
                    {
                        await Task.Delay(900, lifetime.Token);
                        if (step != 0 || match.IsHost) await session.Press(step == 3 ? 8 : 1, 220, lifetime.Token);
                        await match.Exchange("TRACE-MENU-" + step, TimeSpan.FromSeconds(10), lifetime.Token);
                    }
                    session.Input(1, -1);
                }
                else
                {
                    if (entered != "已进入原作对战") throw new IOException(entered);
                    // Brief opposing movements give each input stream visible transitions.
                    await Task.Delay(2500, lifetime.Token);
                    await session.Press(seat % 2 == 1 ? 16 : 32, 220, lifetime.Token);
                    await session.Press(1, 150, lifetime.Token);
                }
                Console.WriteLine("Original arena");
                var completed = session.ReadMatchOutcome();
                await Task.WhenAny(completed, Task.Delay(Timeout.Infinite, lifetime.Token));
                lifetime.Token.ThrowIfCancellationRequested();
                var outcome = await completed;
                if (outcome == null || outcome[0] != count) throw new IOException("Original result unavailable");
                Console.WriteLine("Result " + String.Join(",", outcome.Take(2 + count)));
                await session.WaitForResultPeers();
                return 0;
            }
            finally { await session.Stop(); }
        }
        catch (Exception error)
        {
            Console.Error.WriteLine(error);
            return 1;
        }
    }

    private static void SaveInitialFiles(Game game, PreparedRom rom)
    {
        string destination = Path.Combine(Environment.GetEnvironmentVariable("BOKSOL_TRACE_DIRECTORY"), "initial");
        Directory.CreateDirectory(destination);
        string state = game.Id + (game.IsDs ? ".ml1" : "-01.sgm");
        File.Copy(Path.Combine(Path.GetDirectoryName(rom.Path), state), Path.Combine(destination, state));
        File.Copy(Path.ChangeExtension(rom.Path, ".sav"), Path.Combine(destination, game.Id + ".sav"));
        foreach (string suffix in new[] { ".b2loadout", ".b3garage", ".dsrules", ".dsloadout" })
        {
            string sidecar = Path.ChangeExtension(rom.Path, suffix);
            if (File.Exists(sidecar)) File.Copy(sidecar, Path.Combine(destination, game.Id + suffix));
        }
    }
}
