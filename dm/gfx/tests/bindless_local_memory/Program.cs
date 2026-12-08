// Run with dotnet run --project dm/gfx/tests/bindless_local_memory.
using Ryujinx.Graphics.Shader;
using Ryujinx.Graphics.Shader.IntermediateRepresentation;
using Ryujinx.Graphics.Shader.Translation.Optimizations;
using System;
using static Ryujinx.Graphics.Shader.IntermediateRepresentation.OperandHelper;

static void Expect(bool condition, string message)
{
    if (!condition) throw new InvalidOperationException(message);
}

static Operand Combine(BasicBlock block, int textureWord, bool reverse = false)
{
    Operand result = Local();
    Operand texture = new(2, textureWord);
    Operand sampler = new(2, 0x570 / 4);
    block.Append(new Operation(Instruction.BitwiseOr, result, reverse ? sampler : texture, reverse ? texture : sampler));
    return result;
}

static Operand LoadSlot(BasicBlock block, int slot)
{
    Operand result = Local();
    block.Append(new Operation(Instruction.Load, StorageKind.LocalMemory, result, Const(0), Const(slot)));
    return result;
}

static void StoreSlot(BasicBlock block, Operand slot, Operand value) =>
    block.Append(new Operation(Instruction.Store, StorageKind.LocalMemory, null, Const(0), slot, value));

static TextureOperation ReadBuffer(BasicBlock block, Operand handle)
{
    TextureOperation read = new(Instruction.TextureSample, SamplerType.TextureBuffer, TextureFormat.Unknown,
        TextureFlags.Bindless, 0, 0, 0, [Local()], [handle, Const(0)]);
    block.Append(read);
    return read;
}

static void CheckJoin(string hazard)
{
    BasicBlock entry = new(0), left = new(1), right = new(2), merge = new(3);
    entry.Next = left;
    entry.Branch = right;
    left.Next = merge;
    right.Next = merge;
    const int textureWord = 0x168 / 4;
    StoreSlot(left, Const(9), Combine(left, textureWord));
    if (hazard != "uninitialized")
    {
        StoreSlot(right, Const(9), Combine(right, hazard == "different" ? textureWord + 2 : textureWord, reverse: true));
    }
    if (hazard == "alias") StoreSlot(right, Local(), Const(0));
    if (hazard == "call") right.Append(new Operation(Instruction.Call, null, Const(1)));

    Operand spill = LoadSlot(merge, 9);
    StoreSlot(merge, Const(37), spill);
    Operand reload = LoadSlot(merge, 37);
    TextureOperation read = ReadBuffer(merge, reload);
    StoreSlot(merge, Const(37), Const(0));
    BindlessLocalMemory.RunPass([entry, left, right, merge]);

    if (hazard != "none")
    {
        Expect(read.GetSource(0) == reload, $"Replaced a handle across a {hazard} path");
        return;
    }

    Expect(read.GetSource(0).AsgOp is Operation { Inst: Instruction.BitwiseOr }, "The two-spill handle was lost");
    Operation handle = (Operation)read.GetSource(0).AsgOp;
    Expect(handle.GetSource(0).Type == OperandType.ConstantBuffer && handle.GetSource(0).GetCbufOffset() == textureWord &&
           handle.GetSource(1).Type == OperandType.ConstantBuffer && handle.GetSource(1).GetCbufOffset() == 0x570 / 4,
           "The forwarded handle names the wrong descriptor words");
}

foreach (string hazard in new[] { "none", "alias", "call", "different", "uninitialized" }) CheckJoin(hazard);
Console.WriteLine("Bindless local-memory tests passed");
