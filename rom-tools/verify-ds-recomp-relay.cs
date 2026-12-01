// SPDX-License-Identifier: MPL-2.0
using Boksol;
using System;
using System.IO;
using System.Threading;
using System.Threading.Tasks;

internal static class DsRelayCheck
{
    private static async Task<int> Main(string[] args)
    {
        if (args.Length != 4 || !Int32.TryParse(args[2], out int seat) ||
            !Int32.TryParse(args[3], out int count) || count < 2 || count > 4 || seat < 1 || seat > count ||
            !RemoteRoom.TryAddress(args[0], out var address) || address == null)
        {
            Console.Error.WriteLine("Usage: DsRelayCheck <ws-url> <room-code> <seat> <seat-count>");
            return 2;
        }
        try
        {
            string code = args[1];
            var game = Array.Find(Game.All, title => title.IsDs);
            using var room = new CodeRoom();
            using var start = new SemaphoreSlim(0, 1);
            using var time = new CancellationTokenSource(TimeSpan.FromSeconds(60));
            int issued = 0;
            var progress = new Progress<RoomRoster>(roster =>
            {
                Console.WriteLine($"Roster {roster.LocalSeat} {roster.Joined}");
                if (roster.CanStart && roster.Joined == count && Interlocked.Exchange(ref issued, 1) == 0)
                    start.Release();
            });
            using var match = await room.Find(code, game.Id, game.KnownHash, address, "DS-" + seat, count, progress, start);
            if (match.Seat != seat || match.Count != count || match.Remote == null)
                throw new IOException("Wrong relay seat or room count.");
            using var rtc = await RoomRtc.Connect(match, true, time.Token);
            using var relay = new DsNativeWirelessRelay(rtc != null ? rtc : (IRemoteGameTransport)match.Remote, seat, count);
            Console.WriteLine($"Relay {relay.Port} {relay.Token} {(rtc != null ? "WebRTC" : "WebSocket")}");
            var quit = Task.Run(Console.ReadLine);
            if (await Task.WhenAny(relay.Completion, quit) == relay.Completion) await relay.Completion;
            return 0;
        }
        catch (Exception ex)
        {
            Console.WriteLine(ex.Message);
            return 1;
        }
    }
}
