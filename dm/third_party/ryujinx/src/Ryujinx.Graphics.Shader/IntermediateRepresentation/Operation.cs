using System;
using System.Diagnostics;

namespace Ryujinx.Graphics.Shader.IntermediateRepresentation
{
    [Flags]
    enum FmulRzFlags : byte
    {
        None = 0,
        Deferred = 1 << 0,
        Ftz = 1 << 1,
        Fmz = 1 << 2,
    }

    class Operation : INode
    {
        public Instruction Inst { get; private set; }
        public StorageKind StorageKind { get; }

        public bool ForcePrecise { get; set; }

        // nxnative: deferred unscaled f32 FMUL.RZ resolved in SSA (Optimizer.NarrowDirectedFmulRz).
        public FmulRzFlags FmulRzFlags { get; set; }

        // nxnative: the words of one 64- or 128-bit global load (LDG.64 / LDG.128), which the emitters split into 32-bit loads: the access's word count (2 or 4) on each of
        // them and the word's index, 0 on none other. GlobalToStorage reads such an access through the pool table as one vector load (TryGenerateRawStorageOp)
        public int GlobalVectorCount { get; set; }
        public int GlobalVectorWord { get; set; }
        // nxnative: which LDG the word belongs to, the same on all words of one access and different for each access of a function (EmitterContext.GlobalVectorGroups):
        // two LDG.128 of one block have the same count, so the word index alone does not tell their words apart
        public int GlobalVectorGroup { get; set; }

        // nxnative: Ampere .STRONG.GPU / .STRONG.SYS global load or store (SM80+ memory scope/order bits 77..80 = 0x7 / 0xa); GlobalToStorage marks the resolved storage
        // buffer coherent (SPIR-V Decoration.Coherent -> MSL 3.2 `coherent device`) so Apple7/Apple8 per-core L1 caches stay coherent across threadgroups.
        public bool GlobalCoherent { get; set; }

        private Operand[] _dests;

        public Operand Dest
        {
            get
            {
                return _dests.Length != 0 ? _dests[0] : null;
            }
            set
            {
                if (value != null)
                {
                    if (value.Type == OperandType.LocalVariable)
                    {
                        value.AsgOp = this;
                    }

                    _dests = [value];
                }
                else
                {
                    _dests = [];
                }
            }
        }

        public int DestsCount => _dests.Length;

        private Operand[] _sources;

        public int SourcesCount => _sources.Length;

        public int Index { get; }

        private Operation(Operand[] sources)
        {
            // The array may be modified externally, so we store a copy.
            _sources = (Operand[])sources.Clone();

            for (int index = 0; index < _sources.Length; index++)
            {
                Operand source = _sources[index];

                if (source.Type == OperandType.LocalVariable)
                {
                    source.UseOps.Add(this);
                }
            }
        }

        public Operation(Instruction inst, int index, Operand[] dests, Operand[] sources) : this(sources)
        {
            Inst = inst;
            Index = index;

            if (dests != null)
            {
                // The array may be modified externally, so we store a copy.
                _dests = (Operand[])dests.Clone();

                for (int dstIndex = 0; dstIndex < dests.Length; dstIndex++)
                {
                    Operand dest = dests[dstIndex];

                    if (dest != null && dest.Type == OperandType.LocalVariable)
                    {
                        dest.AsgOp = this;
                    }
                }
            }
            else
            {
                _dests = [];
            }
        }

        public Operation(Instruction inst, Operand dest, params Operand[] sources) : this(sources)
        {
            Inst = inst;

            if (dest != null)
            {
                dest.AsgOp = this;

                _dests = [dest];
            }
            else
            {
                _dests = [];
            }
        }

        public Operation(Instruction inst, StorageKind storageKind, Operand dest, params Operand[] sources) : this(sources)
        {
            Inst = inst;
            StorageKind = storageKind;

            if (dest != null)
            {
                dest.AsgOp = this;

                _dests = [dest];
            }
            else
            {
                _dests = [];
            }
        }

        public Operation(Instruction inst, int index, Operand dest, params Operand[] sources) : this(inst, dest, sources)
        {
            Index = index;
        }

        public void AppendDests(Operand[] operands)
        {
            int startIndex = _dests.Length;

            Array.Resize(ref _dests, startIndex + operands.Length);

            for (int index = 0; index < operands.Length; index++)
            {
                Operand dest = operands[index];

                if (dest != null && dest.Type == OperandType.LocalVariable)
                {
                    Debug.Assert(dest.AsgOp == null);
                    dest.AsgOp = this;
                }

                _dests[startIndex + index] = dest;
            }
        }

        public void AppendSources(Operand[] operands)
        {
            int startIndex = _sources.Length;

            Array.Resize(ref _sources, startIndex + operands.Length);

            for (int index = 0; index < operands.Length; index++)
            {
                Operand source = operands[index];

                if (source.Type == OperandType.LocalVariable)
                {
                    source.UseOps.Add(this);
                }

                _sources[startIndex + index] = source;
            }
        }

        public Operand GetDest(int index)
        {
            return _dests[index];
        }

        public Operand GetSource(int index)
        {
            return _sources[index];
        }

        public void SetDest(int index, Operand dest)
        {
            Operand oldDest = _dests[index];

            if (oldDest != null && oldDest.Type == OperandType.LocalVariable)
            {
                oldDest.AsgOp = null;
            }

            if (dest != null && dest.Type == OperandType.LocalVariable)
            {
                dest.AsgOp = this;
            }

            _dests[index] = dest;
        }

        public void SetSource(int index, Operand source)
        {
            Operand oldSrc = _sources[index];

            if (oldSrc != null && oldSrc.Type == OperandType.LocalVariable)
            {
                oldSrc.UseOps.Remove(this);
            }

            if (source != null && source.Type == OperandType.LocalVariable)
            {
                source.UseOps.Add(this);
            }

            _sources[index] = source;
        }

        public void InsertSource(int index, Operand source)
        {
            Operand[] newSources = new Operand[_sources.Length + 1];

            Array.Copy(_sources, 0, newSources, 0, index);
            Array.Copy(_sources, index, newSources, index + 1, _sources.Length - index);

            newSources[index] = source;

            if (source != null && source.Type == OperandType.LocalVariable)
            {
                source.UseOps.Add(this);
            }

            _sources = newSources;
        }

        protected void RemoveSource(int index)
        {
            SetSource(index, null);

            Operand[] newSources = new Operand[_sources.Length - 1];

            Array.Copy(_sources, 0, newSources, 0, index);
            Array.Copy(_sources, index + 1, newSources, index, _sources.Length - (index + 1));

            _sources = newSources;
        }

        public void TurnIntoCopy(Operand source)
        {
            TurnInto(Instruction.Copy, source);
        }

        public void TurnInto(Instruction newInst, Operand source)
        {
            Inst = newInst;

            foreach (Operand oldSrc in _sources)
            {
                if (oldSrc != null && oldSrc.Type == OperandType.LocalVariable)
                {
                    oldSrc.UseOps.Remove(this);
                }
            }

            if (source.Type == OperandType.LocalVariable)
            {
                source.UseOps.Add(this);
            }

            _sources = [source];
        }

        public void TurnDoubleIntoFloat()
        {
            if ((Inst & ~Instruction.Mask) == Instruction.FP64)
            {
                Inst = (Inst & Instruction.Mask) | Instruction.FP32;
            }
            else
            {
                switch (Inst)
                {
                    case Instruction.ConvertFP32ToFP64:
                    case Instruction.ConvertFP64ToFP32:
                        Inst = Instruction.Copy;
                        break;
                    case Instruction.ConvertFP64ToS32:
                        Inst = Instruction.ConvertFP32ToS32;
                        break;
                    case Instruction.ConvertFP64ToU32:
                        Inst = Instruction.ConvertFP32ToU32;
                        break;
                    case Instruction.ConvertS32ToFP64:
                        Inst = Instruction.ConvertS32ToFP32;
                        break;
                    case Instruction.ConvertU32ToFP64:
                        Inst = Instruction.ConvertU32ToFP32;
                        break;
                }
            }
        }
    }
}
