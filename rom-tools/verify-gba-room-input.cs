// SPDX-License-Identifier: MPL-2.0
using Boksol;
using System;
using System.IO;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;

internal static class GbaRoomInputCheck
{
    private const int Seats = 4;
    private enum Case { Ordered, DifferentState, WrongFrame }

    private sealed class Wire : IRemoteGameTransport
    {
        private readonly RemoteRoom.PacketQueue[,] messages;
        private readonly int seat;
        private readonly Case test;

        public Wire(RemoteRoom.PacketQueue[,] messages, int seat, Case test)
        {
            this.messages = messages;
            this.seat = seat;
            this.test = test;
        }

        public Task SendGame(int destination, ArraySegment<byte> packet, CancellationToken stop)
        {
            stop.ThrowIfCancellationRequested();
            byte[] bytes = packet.ToArray();
            if (test == Case.WrongFrame && seat == 3 && bytes.Length == 6 && bytes[0] == 8)
                bytes[0] = 9;
            messages[destination - 1, seat - 1].Put(bytes);
            return Task.CompletedTask;
        }

        public Task<byte[]> ReadGame(int source, CancellationToken stop) => messages[seat - 1, source - 1].Take(stop);
    }

    private static async Task Verify(Case test)
    {
        using var stop = new CancellationTokenSource(TimeSpan.FromSeconds(10));
        var messages = new RemoteRoom.PacketQueue[Seats, Seats];
        for (int i = 0; i < Seats; ++i)
            for (int j = 0; j < Seats; ++j)
                messages[i, j] = new RemoteRoom.PacketQueue();
        var links = Enumerable.Range(1, Seats).Select(seat => new GbaFrameLink(new Wire(messages, seat, test), seat, Seats)).ToArray();
        var tasks = links.Select((link, index) => Task.Run(async () =>
        {
            var digest = new byte[32];
            if (test == Case.DifferentState && index == 2) digest[0] = 255;
            try
            {
                for (int frame = 0; frame < 704; ++frame)
                {
                    var row = await link.Next(Buttons(frame, index), () => digest, stop.Token);
                    for (int seat = 0; seat < Seats; ++seat)
                    {
                        int expected = frame < 8 ? 0 : Buttons(frame - 8, seat);
                        if (row[seat] != expected) throw new IOException("Input sequence mismatch.");
                    }
                }
                return false;
            }
            catch (IOException ex) when (index == 0 && test != Case.Ordered &&
                ex.Message.Contains(test == Case.DifferentState ? "分歧" : "无效"))
            {
                stop.Cancel();
                return true;
            }
            catch (OperationCanceledException) when (index > 0 && test != Case.Ordered && stop.IsCancellationRequested)
            {
                return false;
            }
        })).ToArray();

        try
        {
            var results = await Task.WhenAll(tasks);
            if (results[0] != (test != Case.Ordered)) throw new IOException("Unexpected native link acceptance.");
        }
        finally { foreach (var link in links) link.Dispose(); }
    }

    private static int Buttons(int frame, int seat) => (frame * (seat + 1) + 39) & 0x3ff;

    private static async Task Main()
    {
        await Verify(Case.Ordered);
        await Verify(Case.DifferentState);
        await Verify(Case.WrongFrame);
        Console.WriteLine("Four seats matched across 704 frames. Different state hashes and wrong frame numbers were rejected.");
    }
}
