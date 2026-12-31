using Ryujinx.Graphics.Shader.Decoders;
using Ryujinx.Graphics.Shader.Instructions;
using System.Collections.Generic;
using System.Linq;

namespace Ryujinx.Graphics.Shader.Translation
{
    // NVN2's fragment shader interlock, which GLSLC writes inline: the last lane of a warp waits (LD.U16) until the counter of its SR_ORDERING_TICKET comes up and adds to it after the
    // critical section (RED.ADD); a mask of live lanes per warp (LD / ST) lets a warp that diverged release once. The counters lie in a driver buffer whose address is c[0][0x650].
    // Metal orders the pixels itself (FSIBegin: raster order groups), so the protocol goes: its loads give 0 (the ticket reads 0 too, so no wait), its stores and adds are left out.
    // The address itself reads 0 (IsCounterAddress): the host has no such buffer, and refuses a shader that reads a driver constant it cannot fill.
    static class AmpereInterlock
    {
        private const int CounterAddress = 0x650;
        private const int MaxDepth = 6;

        public static bool RunPass(DecodedProgram program)
        {
            List<InstOp> ops = program.MainFunction.Blocks.SelectMany(x => x.OpCodes).OrderBy(x => x.Address).ToList();

            if (!ops.Any(ReadsTicket))
            {
                return false;
            }

            HashSet<ulong> protocol = [];

            for (int index = 0; index < ops.Count; index++)
            {
                AmpereOp op = new(ops[index]);

                if (op.Opcode is 0x980 or 0x385 or 0x98e && FromCounters(ops, index, op.Ra, 0))
                {
                    protocol.Add(ops[index].Address);
                }
            }

            if (protocol.Count == 0)
            {
                return false;
            }

            foreach (Block block in program.MainFunction.Blocks)
            {
                for (int index = 0; index < block.OpCodes.Count; index++)
                {
                    InstOp op = block.OpCodes[index];

                    if (protocol.Contains(op.Address))
                    {
                        InstEmitter emitter = new AmpereOp(op).Opcode == 0x980 ? InstEmit.AInterlockLoad : InstEmit.ANop;
                        block.OpCodes[index] = new InstOp(op.Address, op.RawOpCode, op.RawOpCodeHi, op.Name, emitter, op.Props);
                    }
                }
            }

            return true;
        }

        public static bool IsCounterAddress(int bank, int offset)
        {
            return bank == 0 && (offset == CounterAddress || offset == CounterAddress + 4);
        }

        private static bool ReadsTicket(InstOp inst)
        {
            AmpereOp op = new(inst);

            return op.Opcode is 0x919 or 0x9c3 && op.Bits(72, 80) == (int)SReg.OrderingTicket;
        }

        // Whether a register before ops[index] was computed from c[0][0x650] by additions and moves
        private static bool FromCounters(List<InstOp> ops, int index, int register, int depth)
        {
            if (register == RegisterConsts.RegisterZeroIndex || depth > MaxDepth)
            {
                return false;
            }

            while (--index >= 0)
            {
                AmpereOp op = new(ops[index]);

                if (op.Rd != register)
                {
                    continue;
                }

                if (op.Opcode is 0x980 or 0x981 or 0x381)
                {
                    return false;
                }

                if ((op.Opcode & 0x1ff) is not (0x002 or 0x010 or 0x011 or 0x024))
                {
                    continue;
                }

                if (op.Form is 3 or 5 && op.Bits(54, 59) == 0 && op.Bits(38, 54) == CounterAddress)
                {
                    return true;
                }

                if (FromCounters(ops, index, op.Ra, depth + 1) ||
                    (op.Form == 1 && FromCounters(ops, index, op.Rb, depth + 1)) ||
                    FromCounters(ops, index, op.Rc, depth + 1))
                {
                    return true;
                }

                if (op.Pred == RegisterConsts.PredicateTrueIndex && !op.PredInv)
                {
                    return false;
                }
            }

            return false;
        }
    }
}
